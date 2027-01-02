"""``RowIndexReads``: pages of a transcript through a sparse index of its rows.

Part of the ``kiro_crew.history_projection`` family, which is its import path and its patch
surface. :class:`~kiro_crew.history_projection_reads.TranscriptReadProjection` is built on it.

An index counts the message rows of one file and keeps the byte where every stride-th of them
begins, so a page decodes its own rows and at most one stride before them. Building one reads
and parses the whole file. What is known of a file therefore outlives its revision, as a
:class:`~kiro_crew.history_cache._KeptRowIndex`, and the next index goes on from there:

* This process alone wrote since (:mod:`kiro_crew.history_line_writes` says how that is
  known): the rows are where they were, moved by what the first line grew. Only the bytes
  behind them are read.
* Otherwise the file must show that it still holds the rows: a digest of windows around each
  checkpoint (:mod:`kiro_crew.history_page_index`). That is one read per checkpoint, of which
  a long chat has many hundreds, and each read gives the interpreter lock away and waits for it
  again. It is also made when the file has grown a good deal, whoever wrote it.
"""

from __future__ import annotations

import io
import json
import os
from bisect import bisect_left, bisect_right
from collections.abc import Callable
from pathlib import Path
from typing import IO, cast

from kiro_crew import history_late_results as late
from kiro_crew import history_line_writes, history_patience
from kiro_crew.history_cache import (
    FileStamp,
    _KeptRowIndex,
    _TranscriptIndexBase,
    _TranscriptRowIndexEntry,
)
from kiro_crew.history_projection_contract import (
    _TRANSCRIPT_PAGE_INDEX_MAX_CHECKPOINTS,
    _TRANSCRIPT_PAGE_INDEX_STRIDE,
)
from kiro_crew.history_tab_chains import TabChainReads
from kiro_crew.jsonl_util import raise_if_splitlines_boundary, strict_raw_records_with_offsets


class _RowScan:
    """The rows counted so far, and the checkpoints kept of them.

    Begins at byte 0, or where an index that is known to hold ended.
    """

    __slots__ = ("checkpoints", "end", "row_count", "stride", "whole_line")

    def __init__(
        self, end: int = 0, row_count: int = 0, checkpoints: tuple[tuple[int, int], ...] = ()
    ) -> None:
        self.end = end
        self.row_count = row_count
        self.checkpoints = list(checkpoints)
        self.stride = (
            checkpoints[1][0] - checkpoints[0][0]
            if len(checkpoints) > 1
            else _TRANSCRIPT_PAGE_INDEX_STRIDE
        )
        #: The last record ended on a newline, so another scan can go on at ``end``.
        self.whole_line = end > 0

    def take(self, start: int, end: int, raw: bytes, row: dict | None) -> None:
        """Count the record *raw* between two bytes of the file, which holds *row*."""
        self.end = end
        self.whole_line = raw.endswith(b"\n")
        if row is None:
            return
        if self.row_count % self.stride == 0:
            self.checkpoints.append((self.row_count, start))
            if len(self.checkpoints) > _TRANSCRIPT_PAGE_INDEX_MAX_CHECKPOINTS:
                # Bound the retained index: keep every other checkpoint and
                # double the stride. Kept rows are multiples of the old
                # stride at even positions, hence of the new stride too.
                self.checkpoints = self.checkpoints[::2]
                self.stride *= 2
        self.row_count += 1


class _EndsAt:
    """An open file that ends at byte *end*, for the framer, which reads a megabyte at a time."""

    __slots__ = ("_at", "_left", "_read")

    def __init__(self, handle: IO[bytes], at: int, end: int) -> None:
        self._read = handle.read
        self._at = at
        self._left = max(0, end - at)

    def tell(self) -> int:
        """Where the reading begins, which is all the framer asks."""
        return self._at

    def read(self, size: int) -> bytes:
        data = self._read(min(size, self._left)) if self._left else b""
        self._left -= len(data)
        return data


class RowIndexReads(TabChainReads):
    """The row index of a transcript and the reads that find their rows through it."""

    @staticmethod
    def _message_record(raw: bytes) -> dict | None:
        """Decode one record using the full-reader's skip semantics.

        Malformed JSON is skipped exactly as the full reader skips it. Bytes that
        are not valid UTF-8 are replaced with U+FFFD, as the full reader's
        text-mode read replaces them, so a row counts here exactly when it counts
        there and no cursor above it shifts. A multi-byte sequence never holds
        ``0x0A``, so replacing per record gives the text a whole-file replace gives.
        Decoding explicitly, rather than letting ``json.loads(bytes)`` sniff a BOM
        or accept ``surrogatepass`` escapes, keeps this reader's notion of a valid
        row identical to the text-mode full reader's. A record the full reader's ``splitlines()``
        would break into several fragments is refused outright
        (:class:`SplitlinesBoundaryRecord`): the caller hands the read to that
        reader instead of building an index that disagrees with it.
        """
        text = raw.decode("utf-8", errors="replace")
        raise_if_splitlines_boundary(text)
        # Match the full reader exactly: ``str.strip`` (Unicode whitespace) like
        # its per-line strip, and skip only ``json.JSONDecodeError``. Any other
        # ``ValueError`` (an int past ``sys.get_int_max_str_digits()``) fails
        # the full reader closed, so it propagates here; swallowing it would
        # shift every cursor above.
        try:
            data = json.loads(text.strip())
        except json.JSONDecodeError:
            return None
        if not isinstance(data, dict) or data.get("_type") == "metadata":
            return None
        return data

    @staticmethod
    def _file_stamp(path: Path) -> FileStamp | None:
        """Stat ``path``; ``None`` only when it does not exist.

        Only a missing file is the empty transcript. Any other ``OSError`` (a
        permission denial, an I/O error) propagates so the caller retries or
        answers unreadable, instead of serving ``total=0`` for history that is
        there but could not be stat'ed.

        ``ctime`` is part of the stamp because a writer outside this
        process can restore ``mtime`` after a same-size in-place rewrite, and
        such a writer never bumps the invalidation generation; on POSIX
        ``ctime`` cannot be set from user space, so that rewrite still misses
        the cache. (On Windows the component is the creation time, see
        :func:`~kiro_crew.platform_compat.change_ns`, so it is inert there: the
        generation remains the in-process guard, and such a rewrite stays unseen
        until the content is checked again.)
        """
        try:
            return history_line_writes.file_stamp(path.stat())
        except FileNotFoundError:
            return None

    @staticmethod
    def _handle_extends_base(
        handle: IO[bytes], base: _TranscriptIndexBase
    ) -> _TranscriptIndexBase | None:
        """*base* moved onto the open file when that file still holds its rows, else ``None``.

        Judged on the handle the caller then scans, never on the path, so a file
        replaced between the check and the scan cannot be resumed from another
        file's offsets. See :func:`kiro_crew.history_page_index.relocate`: the
        content decides, so a copied, restored or rewritten file with the same rows
        resumes, and one whose rows changed is rescanned.
        """
        from kiro_crew import history_page_index

        return history_page_index.relocate(handle, base)

    def _followed(
        self, path: Path, stamp: FileStamp, kept: _KeptRowIndex | None
    ) -> _KeptRowIndex | None:
        """*kept* for the file *path* is at *stamp*, when this process alone wrote since."""
        if kept is None or kept.mark is None:
            return None
        mark = history_line_writes.follow(path, stamp, kept.mark)
        if mark is None or mark == kept.mark:
            return None if mark is None else kept
        if kept.checkpoints and kept.checkpoints[0][1] == 0:
            return None  # the first line was row 0, and another stands there now
        from kiro_crew import history_page_index

        moved = mark.moved - kept.mark.moved
        return _KeptRowIndex(
            history_page_index.moved(kept.base, moved),
            mark,
            kept.scanned_end + moved,
            kept.row_count,
            tuple((row, offset + moved) for row, offset in kept.checkpoints),
        )

    def _follow(self, key: str, path: Path, stamp: FileStamp) -> _KeptRowIndex | None:
        """The kept index for the file *path* is at *stamp*, and keep it as it is there.

        A first line of another length moves every row. The base on disk then moves too: a
        process that starts later cannot tell who wrote the line, so it would take no byte as
        free of transient rows (``history_page_index.relocate``) and search the whole file.
        """
        kept = self._log._page_index_kept.get(key)
        followed = self._followed(path, stamp, kept)
        if kept is None or followed is None or followed is kept:
            return followed
        self._log._page_index_kept[key] = followed
        if followed.base.clean_end and followed.base.head_len != kept.base.head_len:
            from kiro_crew import history_page_index

            history_page_index.persist(path, followed.base, force=False)
        return followed

    def line_changed(self, key: str) -> None:
        """Take what is known of *key*'s rows over a write of the first line alone. BLOCKING.

        The writer calls it under the transcript's lock, once the write is reported.
        """
        path = self._log._path(key)
        if (after := history_line_writes.file_stat(path)) is not None:
            self._follow(key, path, history_line_writes.file_stamp(after))

    def _held(self, key: str) -> _KeptRowIndex | None:
        """The kept index for *key*'s file as it is now, None when its rows are not all there.

        BLOCKING. ``OSError`` when the file cannot be read.
        """
        kept = self._log._page_index_kept.get(key)
        path = self._log._path(key)
        stamp = None if kept is None else self._file_stamp(path)
        if kept is None or stamp is None:
            return None
        if (followed := self._followed(path, stamp, kept)) is not None:
            return followed
        with open(path, "rb") as handle:
            base = self._handle_extends_base(handle, kept.base)
        if base is None:
            return None
        return _KeptRowIndex(base, None, base.scanned_end, base.row_count, base.checkpoints)

    def transient_free_prefix(self, key: str) -> int:
        """Bytes at the head of *key*'s file known to hold no transient-role row. BLOCKING."""
        kept = self._log._page_index_kept.get(key)
        if kept is None or not kept.base.clean_end:
            return 0
        try:
            held = self._held(key)
        except OSError:
            return 0
        return 0 if held is None else held.base.clean_end

    def mark_transient_free(self, key: str, end: int) -> None:
        """Record that the file's first *end* bytes hold no transient-role row. BLOCKING.

        Kept only up to the index base's last record boundary, and only while the
        file still holds the base's rows; otherwise nothing is recorded.
        """
        from kiro_crew import history_page_index

        try:
            held = self._held(key)
        except OSError:
            return
        if held is None:
            return
        end = min(end, held.base.scanned_end)
        if end <= held.base.clean_end:
            return
        marked = held.base._replace(clean_end=end)
        self._log._page_index_kept[key] = held._replace(base=marked)
        history_page_index.persist(self._log._path(key), marked, force=True)

    def _row_index(self, key: str) -> _TranscriptRowIndexEntry:
        """Return a sparse valid-message-row index for one file revision."""
        path = self._log._path(key)
        generation = self._log._cache_gen(key)
        stamp = self._file_stamp(path)
        if stamp is None:
            # No file yet (a slot that has not flushed): report a stable empty
            # revision. ``None`` is what the stability re-stat also returns.
            self._log._page_index_cache.pop(key, None)
            return _TranscriptRowIndexEntry(None, generation, 0, ())
        cached = self._log._page_index_cache.get(key)
        if cached is not None and cached.stamp == stamp and cached.generation == generation:
            return cached
        rows = self._followed_rows(key, path, stamp)
        # The rows found from our own writes are those of the file at *stamp* exactly. A
        # scan of the file itself goes on to its end, which may have moved meanwhile.
        exact = rows is not None
        if rows is None:
            rows = self._checked_rows(key, path, stamp)
        entry = _TranscriptRowIndexEntry(stamp, generation, *rows)
        if exact or self._file_stamp(path) == stamp:
            self._log._publish_if_current(
                self._log._page_index_cache,
                key,
                entry,
                key=key,
                gen=generation,
            )
        return entry

    def _followed_rows(
        self, key: str, path: Path, stamp: FileStamp
    ) -> tuple[int, tuple[tuple[int, int], ...]] | None:
        """``(row count, checkpoints)`` of the file at *stamp*, from the kept index and what
        this process appended since.

        None when another writer may have been there, or when the file is due for a look at
        its content again.
        """
        from kiro_crew import history_page_index

        kept = self._follow(key, path, stamp)
        size = stamp[2]
        if kept is None or size < kept.scanned_end or history_page_index.due(kept.base, size):
            return None
        scan = _RowScan(kept.scanned_end, kept.row_count, kept.checkpoints)
        checkpoints = kept.checkpoints
        if size > kept.scanned_end:
            added = self._added_bytes(path, stamp, kept)
            if added is None:
                return None
            self._scan_rows(scan, io.BytesIO(added), path, shift=kept.scanned_end)
            checkpoints = tuple(scan.checkpoints)
            if scan.whole_line:
                kept = kept._replace(
                    scanned_end=scan.end, row_count=scan.row_count, checkpoints=checkpoints
                )
        self._log._page_index_kept[key] = kept
        return scan.row_count, checkpoints

    def _added_bytes(self, path: Path, stamp: FileStamp, kept: _KeptRowIndex) -> bytes | None:
        """What the file at *stamp* holds behind *kept*, None when it is not that file."""
        with history_patience.asked(path) as ask, open(path, "rb") as handle:
            opened = history_line_writes.file_stamp(os.fstat(handle.fileno()))
            if opened != stamp:
                # Another row of ours may have come since. Anything else is another file.
                mark = kept.mark and history_line_writes.follow(path, opened, kept.mark)
                if mark != kept.mark:
                    return None
            handle.seek(kept.scanned_end)
            ask.heard_from(handle)
            size = stamp[2] - kept.scanned_end
            added = handle.read(size)
        return added if len(added) == size else None

    def _checked_rows(
        self, key: str, path: Path, stamp: FileStamp
    ) -> tuple[int, tuple[tuple[int, int], ...]]:
        """``(row count, checkpoints)`` of *path*, from a base its content proves or byte 0."""
        from kiro_crew import history_page_index

        kept = self._log._page_index_kept.get(key)
        mark: history_line_writes.Mark | None = history_line_writes.begin(path, stamp)
        with history_patience.asked(path) as ask, open(path, "rb") as handle:
            ask.heard_from(handle)
            if history_line_writes.file_stamp(os.fstat(handle.fileno())) != stamp:
                mark = None  # not the file the chain begins with
            base = None if kept is None else self._handle_extends_base(handle, kept.base)
            persisted = None
            if base is None:
                # Nothing in memory that fits this file -- a new process, or a
                # rewrite that changed rows -- so try the persisted base before
                # framing from byte 0. It passes the same check or is ignored.
                persisted = history_page_index.load(path)
                if persisted is not None:
                    base = self._handle_extends_base(handle, persisted)
            if base is None:
                scan = _RowScan()
            else:
                # The saved prefix still holds the same rows (moved by the first
                # line's change in length), so only the rows after it need scanning.
                scan = _RowScan(base.scanned_end, base.row_count, base.checkpoints)
            handle.seek(scan.end)
            self._scan_rows(scan, handle, path)
            checkpoints = tuple(scan.checkpoints)
            if scan.end and scan.whole_line:
                # Keep where this scan stopped so the next one can go on from it.
                saved = self._base_of(handle, base, scan, checkpoints)
                if saved is not None:
                    self._log._page_index_kept[key] = _KeptRowIndex(
                        saved, mark, scan.end, scan.row_count, checkpoints
                    )
                    if saved is not persisted:
                        history_page_index.persist(path, saved, force=False)
        return scan.row_count, checkpoints

    @staticmethod
    def _base_of(
        handle: IO[bytes],
        base: _TranscriptIndexBase | None,
        scan: _RowScan,
        checkpoints: tuple[tuple[int, int], ...],
    ) -> _TranscriptIndexBase | None:
        """The base to check the file by next time: *base*, or a new one for all of *scan*.

        A new one reads a window for each checkpoint, the old one has the rows after it
        parsed again. So *base* stands until that is the longer way, or the file has grown
        enough for the base on disk to follow it.
        """
        from kiro_crew import history_page_index

        if (
            base is not None
            and not history_page_index.due(base, scan.end)
            and scan.row_count - base.row_count <= len(base.checkpoints)
        ):
            return base
        # The digest is read from the handle that was scanned, so it
        # describes the same file the offsets came from.
        head_len = base.head_len if base is not None else history_page_index.head_length(handle)
        if head_len is None:
            return None
        digest = history_page_index.body_digest(handle, head_len, scan.end, checkpoints)
        if digest is None:
            return None
        clean_end = 0 if base is None else base.clean_end
        return _TranscriptIndexBase(
            head_len, scan.end, digest, scan.row_count, checkpoints, clean_end
        )

    def _scan_rows(
        self, scan: _RowScan, transcript: IO[bytes], path: Path, *, shift: int = 0
    ) -> None:
        """Count the rows of *transcript* from where it is into *scan*.

        *shift* is the place in the file of *path* where *transcript* begins.
        """
        for start, end, raw in strict_raw_records_with_offsets(transcript, path):
            scan.take(start + shift, end + shift, raw, self._message_record(raw))

    def _read_message_range(
        self,
        key: str,
        start: int,
        end: int,
        index: _TranscriptRowIndexEntry,
        *,
        as_saved: bool = False,
    ) -> list[dict]:
        """Read ``[start, end)`` while decoding at most one extra index stride.

        A result that a later row of the file carries is on its tool row, unless *as_saved*.
        """
        if start >= end or index.row_count == 0 or index.stamp is None:
            return []
        points = index.checkpoints
        logical_row, offset = points[bisect_right(points, start, key=_row_of) - 1]
        # The first checkpoint behind the range says where reading can stop, or the file does.
        behind = bisect_left(points, end, key=_row_of)
        stop = points[behind][1] if behind < len(points) else None
        limit = index.stamp[2] if stop is None else stop

        path = self._log._path(key)
        messages: list[dict] = []
        with open(path, "rb") as handle:
            handle.seek(offset)
            source = cast("IO[bytes]", _EndsAt(handle, offset, limit))
            for after, _record_end, raw in strict_raw_records_with_offsets(source, path):
                message = self._message_record(raw)
                if message is None:
                    continue
                if logical_row >= end:
                    stop = after
                    break
                if logical_row >= start:
                    messages.append(message)
                logical_row += 1
        if as_saved:
            return messages
        return late.merged(messages) if stop is None else late.completed(messages, path, stop)

    def read_rows_from(self, key: str, start: int) -> tuple[list[dict], int] | None:
        """``(rows[start:], row_count)`` of *key*'s own file, without parsing the rows before *start*.

        Served from the message cache when it holds this revision, otherwise
        through the sparse row index, which decodes from the checkpoint at or
        before *start*. The caller holds the transcript lock, so the file
        cannot change between the index and the range read. None when the
        index cannot frame the file the way the full reader does, or when any
        ``OSError`` (a missing file included) interrupts the stat, the index or
        the range read; the caller then reads the whole file, which retries a
        transient error and reads a missing file as empty.
        """
        from kiro_crew.jsonl_util import UnreadableRecord

        path = self._log._path(key)
        try:
            identity = self._log._cache_identity(path.stat())
        except OSError:
            return None
        cached = self._log._msg_cache.get(key)
        if cached and cached[0] == identity and cached[1] == self._log._cache_gen(key):
            return list(cached[2][start:]), len(cached[2])
        try:
            index = self._row_index(key)
            return self._read_message_range(key, start, index.row_count, index), index.row_count
        except (UnreadableRecord, UnicodeDecodeError, OSError):
            return None

    def read_rows_window(
        self,
        key: str,
        plan: Callable[[int], tuple[int, Callable[[list[dict]], bool] | None]],
        *,
        step: int = 256,
    ) -> tuple[list[dict], int, int] | None:
        """``(rows[start:end], row_count, start)``, decoding only as far as *plan* needs.

        ``plan(row_count)`` returns ``(start, enough)``. With ``enough`` None every
        row from *start* is returned, as :meth:`read_rows_from` does. Otherwise rows
        are read *step* at a time and reading stops at the first batch after which
        ``enough(rows)`` is true, so a long tail is not decoded for a caller that
        uses its head. Same cache, index and ``None`` contract as
        :meth:`read_rows_from`; the caller holds the transcript lock.
        """
        from kiro_crew.jsonl_util import UnreadableRecord

        path = self._log._path(key)
        try:
            identity = self._log._cache_identity(path.stat())
        except OSError:
            return None
        cached = self._log._msg_cache.get(key)
        if cached and cached[0] == identity and cached[1] == self._log._cache_gen(key):
            rows_all = cached[2]
            total = len(rows_all)
            start, enough = plan(total)
            start = max(0, min(start, total))
            if enough is None:
                return list(rows_all[start:]), total, start
            end = start
            out: list[dict] = []
            while end < total:
                end = min(total, end + step)
                out = list(rows_all[start:end])
                if enough(out):
                    break
            return out, total, start
        try:
            index = self._row_index(key)
            total = index.row_count
            start, enough = plan(total)
            start = max(0, min(start, total))
            if enough is None:
                return self._read_message_range(key, start, total, index), total, start
            out = []
            pos = start
            while pos < total:
                end = min(total, pos + step)
                out.extend(self._read_message_range(key, pos, end, index))
                pos = end
                if enough(out):
                    break
            return out, total, start
        except (UnreadableRecord, UnicodeDecodeError, OSError):
            return None


def _row_of(checkpoint: tuple[int, int]) -> int:
    return checkpoint[0]
