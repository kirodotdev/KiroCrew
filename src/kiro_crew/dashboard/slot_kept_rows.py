"""What a chat's page took from its transcript, kept while the file stays as it was.

A slot-detail page is made of transcript rows and the slot's window. A transcript nobody
wrote to gives the same rows on each read, so they are kept per chat with the revision they
were read at, and a later page that finds this revision reads no file.

A row the slot's window holds is kept as its ``meta.mid`` alone. The page serves the window's
copy of such a row (``slot_detail._append_unflushed_tail_from_offset``), so the id is all it
takes from the file, and a row that changes in the window is served as it changed. Any other
row is kept decoded: one the window does not hold, one without an id or with an id that is
there twice, and every row of a page whose window has not loaded
(``slot_window_tail.read_row_page``). Readers share such a row and must not change it.

**Why a kept row is the file's.** Two kinds of writer change a transcript:

- This process. Each of its writers moves the file's generation, which the revision holds. So
  the first page after a slot's save reads its rows from the file: the save knows them, but
  not whether another writer changed one in the same tick of the file system's clock.
- Another Kiro Crew process or a person's editor. The file's size, inode, device, mtime or
  ctime moves, and the revision holds them all. What was read is kept only when the stamp
  cannot hide a second write (``history_settled``). On Windows a program can write in place
  and put the old mtime back, and nothing of the stamp moves. So there a chat's page is read
  from the file again ``read_facts.UNSEEN_REWRITE_AGE_S`` after its last reading.

The prompt above a page (``prompt_above``) is kept the same way.

Who may read the chat is decided before its page is read. The rows are the file's own text:
each page masks them as it renders, for the person who asked.

**Bounds.** :data:`_ROWS_MAX_BYTES` for all chats and :data:`_ENTRY_MAX_BYTES` for one. The chat
read longest ago goes first. A chat that is not held, or whose rows are too large to hold, has
its next page read from the file.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Union

from kiro_crew import history_settled
from kiro_crew.dashboard import prompt_above, read_facts
from kiro_crew.dashboard.chat_utils_display import _UNOWED_WINDOW_ROLES
from kiro_crew.dashboard.row_digests import is_written
from kiro_crew.dashboard.state import row_mid
from kiro_crew.history_cache import _LRUCache, retained_bytes

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog
    from kiro_crew.history_projection import ChainRevision, TranscriptPage

#: About 170 chats with a window of 500 rows each, by id.
_ROWS_MAX_BYTES = 8 * 1024 * 1024
#: One chat's share: a window of 20,000 ids, or a page of 500 long rows.
_ENTRY_MAX_BYTES = 2 * 1024 * 1024
_PROMPTS_MAX_BYTES = 1024 * 1024
#: What an entry takes besides what it holds: itself, a name as long as a file's can be,
#: and its places in the cache.
_ENTRY_OVERHEAD = 720

#: A transcript row as it is kept: its id when the window holds it, else the row.
KeptRow = Union[str, "dict[str, Any]"]


class _Kept:
    """The rows of one chat from position *first* of its live rows to the end."""

    __slots__ = ("first", "rows", "revision", "display", "weight", "read_at")

    def __init__(
        self,
        first: int,
        rows: tuple[KeptRow, ...],
        revision: ChainRevision,
        *,
        display: bool = False,
    ) -> None:
        self.first = first
        self.rows = rows
        self.revision = revision
        #: Every row is decoded, and no file of the chat holds a transient one.
        self.display = display
        self.weight = _ENTRY_OVERHEAD + retained_bytes(rows, revision)
        self.read_at = time.monotonic()


class _Prompt:
    """*found*, the newest prompt before a position, in the files at *revision*."""

    __slots__ = ("revision", "found", "weight", "read_at")

    def __init__(self, revision: ChainRevision, found: prompt_above.Found) -> None:
        self.revision = revision
        self.found = found
        self.weight = _ENTRY_OVERHEAD + retained_bytes(found, revision)
        self.read_at = time.monotonic()


_rows: _LRUCache[_Kept] = _LRUCache(
    maxsize=0, max_weight=_ROWS_MAX_BYTES, weigh=lambda kept: kept.weight
)
#: By chat and position. :func:`newest_prompt` fills it.
_prompts: _LRUCache[_Prompt] = _LRUCache(
    maxsize=0, max_weight=_PROMPTS_MAX_BYTES, weigh=lambda kept: kept.weight
)


def clear() -> None:
    """Forget every chat, so each next page is read from its file."""
    _rows.clear()
    _prompts.clear()


def _name(conv_log: ConversationLog, key: str) -> str:
    return f"{conv_log._dir}\x00{key}"


def _keep(name: str, kept: _Kept) -> None:
    if kept.weight <= _ENTRY_MAX_BYTES:
        _rows[name] = kept


def _settled(revision: ChainRevision, began: int) -> bool:
    """Whether no file of *revision* can have been written again under the same stamp."""
    return all(
        stamp is not None and history_settled.settled(stamp[:2], began)
        for _key, stamp, _generation in revision
    )


def _served_rows(window: list[dict]) -> dict[str | None, dict]:
    """The row of *window* by each id, as the merge with the file's rows picks it.

    Without the ids whose row is a card's: the merge has its own rule for an answered one.
    """
    served: dict[str | None, dict] = {}
    for row in window:
        mid = row_mid(row)
        if mid is not None and row.get("role", "assistant") not in _UNOWED_WINDOW_ROLES:
            served.setdefault(mid, row)
    return {mid: row for mid, row in served.items() if is_written(row)}


def _kept_from(
    conv_log: ConversationLog, key: str, probe: TranscriptPage, start: int
) -> _Kept | None:
    """What is kept of *key*, when it holds the rows from *start* on at *probe*'s revision."""
    kept = _rows.get(_name(conv_log, key))
    if kept is None or read_facts.used_up(kept.read_at):
        return None
    return kept if kept.revision == probe.revision and start >= kept.first else None


def suffix_rows(
    conv_log: ConversationLog,
    key: str,
    probe: TranscriptPage,
    start: int,
    window: list[dict],
    *,
    rotated: bool,
) -> list[dict]:
    """*key*'s rows from *start* to the end, for the merge with *window*. BLOCKING.

    *probe* is the page's ``limit=0`` read. The rows are as of its revision: kept ones, or
    the file's, read with that revision pinned, so a write that lands after the probe raises
    ``TranscriptRevisionChanged`` for the caller's retry. A kept id stands for the window's
    own row, which the merge serves for it, so the merged page is the same either way.
    """
    if probe.total <= start:
        return []
    kept = _kept_from(conv_log, key, probe, start)
    rows = None if kept is None else _as_served(kept.rows[start - kept.first :], window, rotated)
    if rows is not None:
        return rows
    began = history_settled.now_ns()
    page = conv_log.read_messages_chained_page(
        key,
        limit=probe.total - start,
        before=probe.total,
        expected_revision=probe.revision,
    )
    if _settled(page.revision, began):
        kept = _Kept(start, _as_kept(page.messages, window), page.revision)
        _keep(_name(conv_log, key), kept)
    return page.messages


def _as_served(rows: Sequence[KeptRow], window: list[dict], rotated: bool) -> list[dict] | None:
    """Kept *rows* with the window's row in place of each id, or None when it has none."""
    if rotated:
        # A rotated chat's window is placed by its oldest row, and by that row's text when it
        # has no id. The text is compared with the file's (``window_starts_on_disk``).
        oldest = next(filter(is_written, window), None)
        if oldest is not None and row_mid(oldest) is None:
            return None
    held = _served_rows(window)
    served = []
    for row in rows:
        if isinstance(row, str):
            if row not in held:
                return None
            row = held[row]
        served.append(row)
    return served


def _as_kept(rows: list[dict], window: list[dict]) -> tuple[KeptRow, ...]:
    """*rows* as read from the file, each one by its id where the merge serves *window*'s."""
    times = Counter(map(row_mid, rows))
    if None in times:
        # The merge then compares texts, so it needs every row.
        return tuple(rows)
    held = _served_rows(window)
    kept: list[KeptRow] = []
    for row in rows:
        mid = row_mid(row)
        kept.append(mid if mid is not None and mid in held and times[mid] == 1 else row)
    return tuple(kept)


def display_rows(
    conv_log: ConversationLog, key: str, probe: TranscriptPage, start: int, end: int
) -> list[dict] | None:
    """*key*'s rows ``[start, end)`` at *probe*'s revision when :func:`keep_display_rows` kept them."""
    kept = _kept_from(conv_log, key, probe, start)
    if kept is None or not kept.display:
        return None
    rows = kept.rows[start - kept.first : end - kept.first]
    return [row for row in rows if isinstance(row, dict)]


def keep_display_rows(
    conv_log: ConversationLog, key: str, page: TranscriptPage, start: int, began: int
) -> None:
    """Keep *page*, *key*'s rows from *start* to the end, read since *began*.

    Only of a chat whose files were searched for a transient row at the same revision.
    """
    if _settled(page.revision, began):
        kept = _Kept(start, tuple(page.messages), page.revision, display=True)
        _keep(_name(conv_log, key), kept)


def newest_prompt(
    conv_log: ConversationLog, key: str, revision: ChainRevision, plan: prompt_above.ScanPlan
) -> prompt_above.Found | None:
    """``prompt_above.finish_scan`` of *plan*, for a page read at *revision*. BLOCKING.

    A scan that finds nothing is not kept: one that failed looks the same.
    """
    if not prompt_above.needs_disk(plan):
        return plan[0]
    _found, end, budget = plan
    name = f"{_name(conv_log, key)}\x00{end}"
    kept = _prompts.get(name)
    if kept is not None and kept.revision == revision and not read_facts.used_up(kept.read_at):
        return kept.found if end - kept.found[0] <= budget else None
    began = history_settled.now_ns()
    found = prompt_above.finish_scan(conv_log, key, plan)
    # The scan pins no revision, so it may have read a later one.
    if found is not None and _settled(revision, began) and _still_at(conv_log, key, revision):
        _prompts[name] = _Prompt(revision, found)
    return found


def _still_at(conv_log: ConversationLog, key: str, revision: ChainRevision) -> bool:
    try:
        return conv_log.read_messages_chained_page(key, limit=0).revision == revision
    except Exception:  # noqa: BLE001 -- the page is read; a failure here only skips the keeping
        return False
