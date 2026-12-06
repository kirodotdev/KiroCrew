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
the resume route, whose first page is counted in live rows.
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


async def live_offset(conv_log: ConversationLog | None, key: str) -> int:
    """How far a cursor counted in *key*'s live rows sits short of the paging corpus.

    The resume route builds its first page from the live window, while the
    client sends its cursor back to slot detail, which pages the corpus. Adding
    this to that page's ``next_before`` and ``total`` makes them the corpus
    positions slot detail serves. 0 when the archive cannot be read: a resume
    does not fail for a derived count.
    """
    try:
        archived = await asyncio.to_thread(count, conv_log, key)
        if archived is None:
            archived = await asyncio.to_thread(_read_prefix, conv_log, key)
    except Exception:
        logger.warning("rotated-archive count failed for %s", key, exc_info=True)
        return 0
    return archived


def _read_prefix(conv_log: ConversationLog | None, key: str) -> int:
    """The archived head slot detail's full reader puts before the live rows. BLOCKING.

    The count the no-limit slot-detail branch advertises, for a chat whose
    record does not vouch for :func:`count`.
    shortcut: a chain member after the first that rotated sandwiches its archive
    between live rows, so no prefix count exists and the cursor stays in live
    rows; upgrade when the resume page is read from the corpus.
    """
    if conv_log is None or conv_log.chain_mid_rotation(key):
        return 0
    from kiro_crew.dashboard.chat_utils_display import _collapse_wire_rows

    return len(_collapse_wire_rows(conv_log.read_rotated_messages_chained(key)))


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
