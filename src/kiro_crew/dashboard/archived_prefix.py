"""A slot-detail page read from the live files of a chat whose transcript has rotated.

A size rotation moves a transcript's oldest rows into ``sessions/archive/``. The
paging corpus (``read_messages_chained_full``) puts them before the live rows, so
a page that lies wholly in the live rows needs to know how many there are and
nothing else about them. A Bot keeps one chat for its whole life and rotates
many times; reading every archived row to serve its newest fifty costs time that
grows with the archive.

:func:`count` gets that number from the chat's record of its archived rows
(``history_archive_text.rotated_row_count``), without opening the archive. The
bounded readers then compose the page in live-chain positions and :func:`settle`
moves it up by the count. Each function answers "the full reader" (``None``, or
true from :func:`reaches`) whenever the page needs archived rows themselves or
the count is not known to be right. :func:`live_offset` hands the same count to
the resume route, whose first page is counted in live rows, and reads the full
corpus when the count cannot place that page.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard import prompt_above
from kiro_crew.dashboard.state import _TRANSIENT_ROLES
from kiro_crew.history_archive_text import rotated_row_count

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog

logger = logging.getLogger(__name__)

#: ``_bounded_slot_page``'s result: rows, total, has_more, first row's position, prompt scan plan.
Page = tuple[list[dict], int, bool, int, Any]


def count(conv_log: ConversationLog | None, key: str) -> int | None:
    """How many archived rows precede *key*'s chained live rows in the paging corpus. BLOCKING.

    That corpus is these rows followed by the live chain only while no chain
    member after the first rotated. ``None`` when one did, or when the first
    member's record does not vouch for its count: the caller reads the corpus.
    0 with no log.
    Raises ``OSError`` when the archive directory cannot be listed.
    """
    if conv_log is None:
        return 0
    keys = conv_log.chained_keys(key) or [key]
    counts = (rotated_row_count(conv_log._dir, k, conv_log._path(k)) for k in keys)
    first = next(counts)
    return None if any(later != 0 for later in counts) else first


async def live_offset(
    conv_log: ConversationLog | None,
    slot: Any,
    key: str,
    live_total: int,
    page: list[dict],
    *,
    window_may_predate_rotation: bool,
) -> int:
    """How far a resume page's cursor, counted in *slot*'s live rows, sits short of the corpus.

    The resume route builds its first page from the slot's window, while the
    client sends its cursor back to slot detail, which pages the corpus. Adding
    this to that page's ``next_before`` and ``total`` makes them the corpus
    positions slot detail serves. *live_total* is the page's own row total in
    live positions (``_disk_older_count`` plus the window), and *page* the rows
    it returns.

    :func:`count` answers it while its record vouches and the window was loaded
    after the newest rotation. A window that may predate one
    (*window_may_predate_rotation*: an open slot keeps the ``_disk_older_count``
    it loaded with) or a count the record does not vouch for is placed in the
    corpus slot detail's full reader serves. 0 for a chat that never rotated,
    for a chain whose later member rotated (:func:`_corpus_offset`), and when
    the archive cannot be read: a resume does not fail for a derived count.
    """
    try:
        archived = await asyncio.to_thread(count, conv_log, key)
        if archived == 0 or (archived is not None and not window_may_predate_rotation):
            return archived
        return await _corpus_offset(conv_log, slot, key, live_total, page)
    except Exception:
        logger.warning("rotated-archive count failed for %s", key, exc_info=True)
        return 0


async def _corpus_offset(
    conv_log: ConversationLog | None, slot: Any, key: str, live_total: int, page: list[dict]
) -> int:
    """Rows of slot detail's full-reader corpus ahead of the window's live positions.

    The window is the corpus's newest rows, so *page*'s first row sits at the
    corpus length less the page rows the corpus holds; the read is the one slot
    detail's full reader makes, unflushed rows included and collapsed the same
    way. A ``done``/``queued`` row or an answered permission card is in the
    window but not in that corpus, so a page row of that kind moves the page's
    first row one place older than its live position says.
    """
    # shortcut: a chain member after the first that rotated puts its archive
    # between live rows, so the window's live rows are not one block of the
    # corpus and no flat offset places them; that chain keeps the live-row
    # cursor. Upgrade by building such a resume page from the corpus itself.
    if conv_log is None or await asyncio.to_thread(conv_log.chain_mid_rotation, key):
        return 0
    from kiro_crew.dashboard.chat_handlers import (
        _UNOWED_WINDOW_ROLES,
        _append_unflushed_tail,
        _collapse_wire_rows,
        _is_answered_permission,
        _snapshot_slot_window,
    )

    corpus = await asyncio.to_thread(conv_log.read_messages_chained_full, key)
    snapshot = _snapshot_slot_window(slot)
    corpus = await asyncio.to_thread(_append_unflushed_tail, slot, corpus, snapshot=snapshot)
    unowed = sum(
        1
        for row in page
        if row.get("role", "assistant") in _UNOWED_WINDOW_ROLES or _is_answered_permission(row)
    )
    corpus_rows = len(await asyncio.to_thread(_collapse_wire_rows, corpus))
    return max(0, corpus_rows - live_total + unowed)


def reaches(archived: int | None, before: int | None, limit: int) -> bool:
    """Whether a page of *limit* rows ending at *before* needs the archive's own rows."""
    return archived is None or (archived > 0 and before is not None and before - limit < archived)


def window_starts_on_disk(
    window: list[dict], disk_suffix: list[dict], same_body: Callable[..., bool]
) -> bool:
    """Whether *window*'s oldest durable row is the first row of *disk_suffix*.

    *disk_suffix* is the live transcript from the slot's ``_disk_older_count``
    on. A rotation moves the file's oldest rows out and leaves that count naming
    a position in the file as it was, so the window rows before the position
    would read as not yet saved and be served twice. The full reader matches the
    window against the archived rows too, so it serves a window this refuses.

    The rows match by ``meta.mid`` when both carry one, else by role and
    *same_body* (``_same_persisted_body``). A window with no durable row has
    nothing on disk to place, so it holds.
    """
    oldest = next((m for m in window if m.get("role", "assistant") not in _TRANSIENT_ROLES), None)
    if oldest is None:
        return True
    if not disk_suffix:
        return False
    on_disk = disk_suffix[0]
    mids = [
        meta.get("mid") if isinstance(meta, dict) else None
        for meta in (oldest.get("meta"), on_disk.get("meta"))
    ]
    if mids[0] and mids[1]:
        return bool(mids[0] == mids[1])
    role = oldest.get("role", "assistant")
    return on_disk.get("role", "assistant") == role and same_body(
        on_disk.get("content", ""),
        oldest.get("content", ""),
        role,
        on_disk.get("ts", ""),
        oldest.get("ts", ""),
    )


async def settle(
    conv_log: ConversationLog, key: str, page: Page, archived: int | None
) -> Page | None:
    """*page*, read from the live chain, at its place after *archived* rows; or ``None``.

    Counts again first. A rotation records its segment after it rewrites the
    live file, so a count that did not move says no rotation landed under the
    read, and one that did sends the request to the full reader.

    The page's prompt scan is finished here, in live-chain positions. ``None``
    as well when the page starts at the first live row (it may be short of rows
    the archive holds) or the scan ran out of live rows with budget left (the
    full reader's goes on into the archive).
    """
    if await asyncio.to_thread(count, conv_log, key) != archived:
        return None
    if not archived:
        return page
    rows, total, _has_more, start, plan = page
    found = None
    if plan is not None:
        found = (
            await asyncio.to_thread(prompt_above.finish_scan, conv_log, key, plan)
            if prompt_above.needs_disk(plan)
            else plan[0]
        )
    if start == 0 or (
        plan is not None and found is None and start < prompt_above.PROMPT_ABOVE_SCAN_ROWS
    ):
        return None
    placed = found and (found[0] + archived, found[1])
    return rows, total + archived, True, start + archived, plan and (placed, 0, 0)
