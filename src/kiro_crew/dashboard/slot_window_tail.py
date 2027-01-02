"""The newest window of a transcript, read through its page index.

A sidebar row's window holds the newest rows of its transcript; the rows before
them stay on disk and page in when someone scrolls up. Building that window from
a full read parses every row ever written. The chained page read decodes only
the newest page (its row index is persisted beside the transcript), and returns
the same rows and the same total the full read gives.

The window also needs how many of the older rows are durable
(``durable_row_count``). That count equals the older row count when no row on
disk carries a transient role, which a byte search over the files proves without
parsing them. When the search finds one, or anything here cannot be read the
fast way, :func:`read_window_tail` returns ``None`` and the caller does the full
read.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, NamedTuple

from kiro_crew import history_settled
from kiro_crew.dashboard import restored_rows, slot_kept_rows
from kiro_crew.dashboard.state import _TRANSIENT_ROLES
from kiro_crew.history import TabFiles

if TYPE_CHECKING:
    from pathlib import Path

    from kiro_crew.history import ConversationLog
    from kiro_crew.history_projection import ChainRevision

#: Any row whose role is transient. A match inside another row's payload only
#: sends the read down the full path, so a false hit costs time, never a row.
#: So does a match of eight blanks beside the colon, more than any writer leaves. It is
#: there to give a match a longest length (:data:`_OVERLAP`).
_TRANSIENT_ROLE = re.compile(
    rb'"role"(?:\s{8}|\s*:\s{8}|\s*:\s*"(?:'
    + b"|".join(re.escape(r.encode()) for r in sorted(_TRANSIENT_ROLES))
    + rb')")'
)
#: What two pieces of a file have in common, so that no match is lost between them: one
#: byte less than the longest.
_OVERLAP = len(b'"role":""') + 2 * 7 + max(map(len, _TRANSIENT_ROLES)) - 1

#: The bytes that one read takes, and about what one call searches. A call keeps the
#: interpreter lock until it returns, and every other thread of the gateway waits for it. So
#: the file is read and not mapped: where a mapped file is not in memory, the disk is read
#: inside the call.
_SEARCH_BYTES = 256 * 1024

#: A fully read tab whose transcript chain is larger than this loads only its newest window.
TAIL_WINDOW_THRESHOLD_BYTES = 16 * 1024 * 1024


class WindowTail(NamedTuple):
    """The newest *rows* of a transcript of *total* rows, *older_durable* of the older ones durable.

    *archived* durable rows of the chat come before all of them, and *files* are those of
    its tab (``restored_rows``).
    """

    rows: list[dict]
    total: int
    older_durable: int
    archived: int = 0
    files: TabFiles = TabFiles()


def _may_hold_transient_rows(conv_log: ConversationLog, key: str) -> bool:
    """Whether *key*'s file may hold a row with a transient role. BLOCKING.

    Searches only the bytes past the prefix the page-index sidecar already proved
    clear, and records the new clear prefix when the search finds none.
    """
    path = conv_log._path(key)
    start = conv_log._read_projection.transient_free_prefix(key)
    try:
        clear = _transient_free_size(path, start)
    except FileNotFoundError:
        return False
    if clear is None:
        return True
    if clear:
        conv_log._read_projection.mark_transient_free(key, clear)
    return False


def may_hold_transient_role(path: Path) -> bool:
    """Whether *path*, an archived segment, may hold a row with a transient role. BLOCKING."""
    try:
        return _transient_free_size(path, 0) is None
    except FileNotFoundError:
        return True


def _transient_free_size(path: Path, start: int) -> int | None:
    """*path*'s size when no byte from *start* on names a transient role, else ``None``."""
    try:
        with open(path, "rb", buffering=0) as handle:
            size = handle.seek(0, 2)
            handle.seek(start)
            text = b""
            while start < size:
                piece = handle.read(_SEARCH_BYTES)
                text = text[-_OVERLAP:] + piece
                # No piece: the file got shorter meanwhile.
                if not piece or _TRANSIENT_ROLE.search(text):
                    return None
                start += len(piece)
            return size
    except FileNotFoundError:
        raise
    except OSError:
        return None


class RowPage(NamedTuple):
    """*rows* of a transcript of *total* rows at *revision*, the first at position *start*."""

    rows: list[dict]
    total: int
    has_more: bool
    start: int
    revision: ChainRevision


def read_row_page(
    conv_log: ConversationLog, key: str, *, limit: int, before: int | None
) -> RowPage | None:
    """One display page of a sidebar row whose window has not loaded, or ``None``. BLOCKING.

    Such a row holds no rows in memory, so its transcript on disk is the whole
    conversation and the page is a plain ranged read: it decodes only the rows
    the page returns and leaves the window unloaded. The same transient-role
    search as :func:`read_window_tail` guards it, because a raw disk row then
    equals its display row (no ``chunk`` run to fold, no ``done`` to drop).
    ``None`` sends the caller down its usual path, which loads the window.

    The newest page is kept, so the next one of a file that stayed as it was reads no row
    and searches nothing (``slot_kept_rows``).
    """
    try:
        probe = conv_log.read_messages_chained_page(key, limit=0)
        end = probe.total if before is None else max(0, min(before, probe.total))
        start = max(0, end - limit)
        rows = slot_kept_rows.display_rows(conv_log, key, probe, start, end)
        if rows is None:
            began = history_settled.now_ns()
            keys = conv_log.chained_keys(key) or [key]
            if any(_may_hold_transient_rows(conv_log, k) for k in keys):
                return None
            # Pinned also when it reads no row: the search is then of the probe's revision.
            page = conv_log.read_messages_chained_page(
                key, limit=end - start, before=end, expected_revision=probe.revision
            )
            rows = page.messages
            if end == probe.total:
                slot_kept_rows.keep_display_rows(conv_log, key, page, start, began)
    except Exception:  # noqa: BLE001 -- the usual path is the authority; let it answer
        return None
    return RowPage(rows, probe.total, start > 0, start, probe.revision)


def read_window_tail(conv_log: ConversationLog, key: str, window: int) -> WindowTail | None:
    """The newest *window* rows of *key*'s chained transcript, or ``None``. BLOCKING.

    ``None`` means the caller must read the transcript in full: a file may hold
    a transient row, the page read refused this transcript, nothing vouches for
    how many archived rows come before it, or some come between its files' live rows.
    """
    try:
        files, keys = restored_rows.tab_chain(conv_log, key)
        page, counts = restored_rows.with_archived(
            conv_log, keys, lambda: conv_log.read_messages_chained_page(key, limit=window)
        )
        # The full read finds where the rows after the last archived one start.
        if counts is None or any(counts[1:]):
            return None
        if any(restored_rows.archive_gap(conv_log, k) for k in keys[1:]):
            return None
        if any(_may_hold_transient_rows(conv_log, k) for k in keys):
            return None
    except Exception:  # noqa: BLE001 -- the full read is the authority; let it answer
        return None
    older = page.total - len(page.messages)
    if older < 0:
        return None
    return WindowTail(page.messages, page.total, older, counts[0], files)


def settles_every_row(meta: Mapping[str, object]) -> bool:
    """Whether *meta* holds a local-turn marker or held notes, settled against every row."""
    from kiro_crew.dashboard.slot_persistence.turn_marker import _local_turn_generation

    return bool(_local_turn_generation(meta) or meta.get("deferred_notes"))


def restored_tail(
    conv_log: ConversationLog, key: str, meta: Mapping[str, object], window: int
) -> restored_rows.RestoredRows | None:
    """The newest *window* rows of a large chat, as :func:`restored_rows.read` gives rows. BLOCKING.

    For a chain over :data:`TAIL_WINDOW_THRESHOLD_BYTES` only, so opening a long chat
    parses one window instead of every row it ever wrote; the rows before it are
    counted as ``skipped``. ``None`` means the caller reads in full: the chain is
    small, the read refused it (:func:`read_window_tail`), or *meta*, its metadata
    line, holds a local-turn marker or held notes, which are settled against every
    on-disk row, the same rule as the startup restore.
    """
    if settles_every_row(meta) or chain_bytes(conv_log, key) <= TAIL_WINDOW_THRESHOLD_BYTES:
        return None
    tail = read_window_tail(conv_log, key, window)
    if tail is None:
        return None
    return restored_rows.RestoredRows(
        tail.rows,
        tail.archived,
        files=tail.files,
        skipped=tail.total - len(tail.rows),
        skipped_durable=tail.older_durable,
    )


#: Newest rows a resume from History keeps as the live window (``_hydrate_slot_from_history``).
RESUME_WINDOW_ROWS = 500


def read_resumed(
    conv_log: ConversationLog, key: str, meta: Mapping[str, object]
) -> restored_rows.RestoredRows:
    """The rows a resume from History hydrates *key* from. BLOCKING.

    The newest window of a large chat (:func:`restored_tail`), else every row
    (:func:`restored_rows.read`).
    """
    tail = restored_tail(conv_log, key, meta, RESUME_WINDOW_ROWS)
    return tail if tail is not None else restored_rows.read(conv_log, key)


def chain_bytes(conv_log: ConversationLog, key: str) -> int:
    """The summed size of *key*'s chained transcript files; ``0`` when unreadable. BLOCKING."""
    try:
        return sum(conv_log._path(k).stat().st_size for k in conv_log.chained_keys(key) or [key])
    except OSError:
        return 0
