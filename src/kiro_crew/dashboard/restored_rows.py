"""The live rows a slot is built from, with how many archived rows come before them.

A slot's absolute positions (a session-control cursor, a turn's crew-log ordinal)
count every durable row the chat ever wrote (``_disk_older_durable_count``). A
size rotation moves the oldest rows into ``sessions/archive/``, and every load
builds the slot from the live files alone, so the load adds the archived rows
back: otherwise a restart moves each position down by the rows a rotation took.

A tab whose transcript is a chain of files reads as each file's archived rows, then
its live ones, file after file. The live rows are then one run only after the last
archived row, and a window may not start before that point (:func:`window_start`): a
row there would be counted past archived rows that come after it. Archived rows that
are gone or damaged end the run too: what comes before the gap is not what the rows
after it go on from.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Mapping
from itertools import islice
from typing import TYPE_CHECKING, Any, TypeVar

from kiro_crew.dashboard.state import durable_row_count
from kiro_crew.history import TabFiles
from kiro_crew.history_archive_text import (
    _discarded_segment,
    lost_segment_paths,
    readable_rotated_count,
    rotated_durable_count,
    rotated_segment_paths,
)

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import _ChatSlot
    from kiro_crew.history import ConversationLog

logger = logging.getLogger(__name__)

T = TypeVar("T")


class RestoredRows(list[dict[str, Any]]):
    """Live rows, oldest first, of a chat with *archived* durable rows in its archive.

    Every archived row comes before ``rows[contiguous]``. The rows before that are
    earlier files' of the tab's chain, and lie among the archived ones. *files* is
    :func:`tab_files` from before the read.

    *skipped* live rows, *skipped_durable* of them durable, come before ``rows[0]``
    and were counted, not read: the newest window of a large chat
    (:func:`~kiro_crew.dashboard.slot_window_tail.restored_tail`). Such rows are
    one run with *contiguous* 0, so they count as the frozen prefix a save keeps.
    """

    def __init__(
        self,
        rows: list[dict[str, Any]],
        archived: int,
        contiguous: int = 0,
        files: TabFiles | None = None,
        *,
        skipped: int = 0,
        skipped_durable: int = 0,
    ) -> None:
        super().__init__(rows)
        self.archived = archived
        self.contiguous = contiguous
        self.files = TabFiles() if files is None else files
        self.skipped = skipped
        self.skipped_durable = skipped_durable

    def with_rows(self, rows: list[dict[str, Any]]) -> RestoredRows:
        """*rows*, one for one in place of these, with the same counts."""
        return RestoredRows(
            rows,
            self.archived,
            self.contiguous,
            self.files,
            skipped=self.skipped,
            skipped_durable=self.skipped_durable,
        )


def read(conv_log: ConversationLog, key: str, *, chained: bool = True) -> RestoredRows:
    """*key*'s live rows (*chained*: of its whole tab chain) and their archived count. BLOCKING.

    The two describe one state of the chat, whatever rotation runs meanwhile.
    """
    files, chain = tab_chain(conv_log, key)
    keys = chain if chained else [key]
    reader = conv_log.read_messages_chained if chained else conv_log.read_messages
    if len(keys) == 1:
        rows, counts = with_archived(conv_log, keys, lambda: reader(key))
        if counts is not None:
            return RestoredRows(rows, counts[0], files=files)
    else:
        parts, counts = with_archived(
            conv_log, keys, lambda: [conv_log.read_messages(one) for one in keys]
        )
        if counts is not None:
            return _joined(parts, _boundaries(conv_log, keys, counts), counts, files)
    # The record does not vouch for an archive: count its rows against the very
    # live rows returned, so a row found in both files counts once.
    parts, counts = [], []
    unread: set[str] = set()
    for one in keys:
        try:
            part, rotated, fresh = conv_log._read_projection.live_and_rotated(one)
            count = durable_row_count(rotated) - durable_row_count(part) + durable_row_count(fresh)
        except OSError:
            # A segment that cannot be read. The chat still opens, as its live rows
            # do; its positions then count only the archived rows that read back.
            part = conv_log.read_messages(one)
            count = readable_rotated_count(conv_log._dir, conv_log._path(one).stem)
            logger.error(
                "The archive of %s is damaged: its message positions count %d archived row(s)",
                one,
                count,
                exc_info=True,
            )
            unread.add(one)
        parts.append(part)
        counts.append(count)
    return _joined(parts, _boundaries(conv_log, keys, counts, unread), counts, files)


def tab_files(conv_log: ConversationLog, key: str) -> TabFiles:
    """The files of *key*'s tab. BLOCKING.

    One deleted before is ``False``: the rows read now never had its own.
    """
    return tab_chain(conv_log, key)[0]


def tab_chain(conv_log: ConversationLog, key: str) -> tuple[TabFiles, list[str]]:
    """:func:`tab_files`, and the keys of the chain it read them from (never empty)."""
    # Watched before anything is read, so no delete from here on is missed.
    tab_id = str(conv_log.get_metadata(key).get("tab_id") or "")
    deletes = conv_log.watch_tab(tab_id) if tab_id else None
    files = TabFiles(dict.fromkeys(set(deletes or ()), False))
    files.deletes = deletes
    keys = conv_log.chained_keys(key) or [key]
    for one in keys:
        if (created := _created_at(conv_log, one)) or conv_log._path(one).exists():
            files[one, created] = True
    return files, keys


def _created_at(conv_log: ConversationLog, key: str) -> str:
    return str(conv_log.get_metadata(key).get("created_at") or "")


def note_files(slot: _ChatSlot, files: TabFiles) -> None:
    """Add *files* to those *slot*'s rows came from or went to.

    One that was gone counts so only for the first load of the slot: later, it went while
    the tab was open.
    """
    noted = slot._disk_tab_files
    if files.deletes is not None:
        noted.deletes = files.deletes
    first = not noted
    for file, there in files.items():
        if there or first:
            noted.setdefault(file, there)


def read_noted(slot: _ChatSlot, conv_log: ConversationLog, key: str) -> list[dict[str, Any]]:
    """*key*'s chained live rows, for *slot* to take rows from: it notes their files. BLOCKING."""
    note_files(slot, tab_files(conv_log, key))
    return conv_log.read_messages_chained(key)


def file_gone(conv_log: ConversationLog, key: str, files: Mapping[tuple[str, str], bool]) -> bool:
    """Whether a file of *key*'s tab went after its *files* were noted, or is going. BLOCKING.

    One written again under its key is another file. One that joined the tab since is not
    among *files*, so the log is asked for it.
    """
    if files and not conv_log.deleted_tab_files(key) <= files.keys():
        return True
    for (one, created), there in files.items():
        if not there:
            continue
        # A delete moves the archive away before the live file goes.
        if conv_log.delete_in_flight(one):
            return True
        if _created_at(conv_log, one) != created if created else not conv_log._path(one).exists():
            return True
    return False


def _boundaries(
    conv_log: ConversationLog, keys: list[str], counts: list[int], unread: Collection[str] = ()
) -> list[bool]:
    """Whether archived rows come before each of *keys*' live ones, readable or not. BLOCKING.

    The archive of an *unread* key failed the read already, so it is not asked again.
    """
    return [
        bool(count) or key in unread or (index > 0 and archive_gap(conv_log, key))
        for index, (key, count) in enumerate(zip(keys, counts))
    ]


def archive_gap(conv_log: ConversationLog, key: str) -> bool:
    """Whether *key* had archived rows, for a key none was counted for: they are gone or
    do not read back, so its live rows do not follow on the file before it. BLOCKING.

    True when the archive cannot be listed.
    """
    try:
        stem = conv_log._path(key).stem
        return bool(lost_segment_paths(conv_log._dir, stem)) or any(
            not _discarded_segment(path) for path in rotated_segment_paths(conv_log._dir, stem)
        )
    except OSError:
        logger.error("The archive of %s could not be listed", key, exc_info=True)
        return True


def _joined(
    parts: list[list[dict[str, Any]]],
    boundaries: list[bool],
    counts: list[int],
    files: TabFiles,
) -> RestoredRows:
    """The chain whose files hold *parts* live and *counts* archived rows, oldest file first."""
    rows: list[dict[str, Any]] = []
    contiguous = 0
    for part, boundary in zip(parts, boundaries):
        if boundary:
            contiguous = len(rows)
        rows.extend(part)
    return RestoredRows(rows, sum(counts), contiguous, files)


def with_archived(
    conv_log: ConversationLog, keys: list[str], read_live: Callable[[], T]
) -> tuple[T, list[int] | None]:
    """``read_live()`` and how many durable archived rows each of *keys* has. BLOCKING.

    The counts are ``None`` when the records do not vouch for it, or when a rotation
    ran during the read. A rotation always rewrites the live file, so files that did
    not change rule one out. When one did (an append), the counts are taken again: a
    rotation writes its segment first and records it last, so the same vouched counts
    on both sides of the read means none ran.
    """
    files = _live_stats(conv_log, keys)
    before = _recorded(conv_log, keys)
    live = read_live()
    if before is None or files == _live_stats(conv_log, keys):
        return live, before
    return live, before if before == _recorded(conv_log, keys) else None


def _live_stats(conv_log: ConversationLog, keys: list[str]) -> list[tuple[int, int, int] | None]:
    """The inode, size and mtime of each of *keys*' live files; ``None`` for one absent."""
    stats: list[tuple[int, int, int] | None] = []
    for key in keys:
        try:
            st = conv_log._path(key).stat()
        except OSError:
            stats.append(None)
        else:
            stats.append((st.st_ino, st.st_size, st.st_mtime_ns))
    return stats


def _recorded(conv_log: ConversationLog, keys: list[str]) -> list[int] | None:
    from kiro_crew.dashboard import slot_window_tail  # call-time: it imports this module

    counts: list[int] = []
    for key in keys:
        try:
            count = rotated_durable_count(
                conv_log._dir, conv_log._path(key), slot_window_tail.may_hold_transient_role
            )
        except OSError:
            return None
        if count is None:
            return None
        counts.append(count)
    return counts


def set_position_base(slot: _ChatSlot, older_durable: int, archived: int) -> None:
    """Point *slot*'s positions past *older_durable* live rows and *archived* ones before them.

    ``_disk_older_rotated_rows`` takes the same count, so the live-file count, which
    stays relative to the live file, still adds up to the base.
    """
    slot._disk_older_durable_count = older_durable + archived
    slot._disk_older_rotated_rows = archived


def window_start(rows: list[dict[str, Any]], limit: int) -> int:
    """Where in *rows* a window of at most the newest *limit* starts.

    Later than *limit* asks for when an archived row comes after that point, so the
    window is one run of the chat and one base places all of it.
    """
    contiguous = rows.contiguous if isinstance(rows, RestoredRows) else 0
    return max(0, len(rows) - limit, contiguous)


def chain_cut(slot: Any) -> int:
    """The live rows of earlier files :func:`window_start` left out of *slot*'s window."""
    earlier = getattr(slot, "_disk_older_chained_rows", 0)
    return earlier if isinstance(earlier, int) else 0


def chained_older(slot: Any) -> int:
    """How many live rows of *slot*'s whole tab chain come before its window.

    ``_disk_older_count`` counts those in the file a save writes. A window cut at an
    archived row (:func:`window_start`) leaves earlier files' rows out of that count;
    a reader that indexes the chained live rows adds them back.
    """
    return (getattr(slot, "_disk_older_count", 0) or 0) + chain_cut(slot)


def set_frozen_prefix(slot: _ChatSlot, rows: list[dict[str, Any]], older: int) -> None:
    """Record the first *older* of *rows* as what *slot* leaves on disk, ahead of its window.

    *older* is :func:`window_start`'s. The rows before ``rows.contiguous`` are earlier
    files', so they count toward the positions and not toward the file a save writes.

    *rows* is what :func:`read` returned, or a plain list for a chat being written
    for the first time (an import), which has no archive. ``islice``, not a slice:
    this runs on the event loop, and a slice would copy the whole prefix.
    """
    archived, earlier, skipped, skipped_durable = (
        (rows.archived, rows.contiguous, rows.skipped, rows.skipped_durable)
        if isinstance(rows, RestoredRows)
        else (0, 0, 0, 0)
    )
    if isinstance(rows, RestoredRows):
        note_files(slot, rows.files)
    slot._disk_older_count = skipped + older - earlier
    slot._disk_older_chained_rows = earlier
    set_position_base(
        slot,
        skipped_durable + durable_row_count(islice(rows, earlier, older)),
        archived + durable_row_count(islice(rows, earlier)),
    )


__all__ = [
    "RestoredRows",
    "archive_gap",
    "chain_cut",
    "chained_older",
    "file_gone",
    "note_files",
    "read",
    "read_noted",
    "set_frozen_prefix",
    "set_position_base",
    "tab_files",
    "window_start",
    "with_archived",
]
