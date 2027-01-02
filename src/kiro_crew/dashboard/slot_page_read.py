"""Everything one slot-detail page needs from disk, read in one worker-thread hop.

A page needs several facts about a chat's files that must hold together: how many archived
rows come before the live ones, the rows after the window's frozen prefix, the older rows the
page reaches into, and the newest prompt above it. A hop to a worker thread waits for the
interpreter twice, so on a busy gateway the hops cost more than the reads. :func:`read_page`
makes them all in one, in the order their checks need:

1. Count the archived rows, and look for the row that the page is asked around. They place
   the page (:class:`_Place`).
2. Read the page's rows, every range pinned to one revision of the live files.
3. Find the prompt above the page.
4. Count the archived rows again. A rotation that landed meanwhile moved rows the page then
   lacks, so a count that differs sends the request to the full reader.
5. Check that the row asked around is on the page. Steps 1 and 2 pin no common revision, so it
   can have moved. The full reader then looks for it in all rows.

A chat nobody wrote to since its last page opens no file in any of them (``slot_kept_rows``).

The window is captured on the event loop, before the hop and again after it. Nothing moved, so
the page composed from the first capture is the one the second would give, and it stands. Else
the page is composed again from the second capture over the disk rows already read, which costs
a second hop: rows a turn added meanwhile are in the page, and a busy turn never spends an
attempt. A trim of the window, or a row gone from it, spends one (``transcript_snapshot.PAGE``).

Access to the chat is decided before this runs.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, NamedTuple

from kiro_crew.dashboard import (
    archived_prefix,
    prompt_above,
    slot_kept_rows,
    slot_window_tail,
    unsaved_notice,
)
from kiro_crew.dashboard.transcript_snapshot import (
    PAGE,
    SNAPSHOT_ATTEMPTS,
    RetryRead,
    SlotView,
    SnapshotUnstable,
    read_consistent_transcript,
    window_dropped_rows,
)
from kiro_crew.history_projection import TranscriptRevisionChanged
from kiro_crew.jsonl_util import OversizedRecord, SplitlinesBoundaryRecord

if TYPE_CHECKING:
    from kiro_crew.dashboard.slot_detail_around import Around
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot
    from kiro_crew.history import ConversationLog
    from kiro_crew.history_projection import ChainRevision

# The route's logger, by name: its other stages log under it, in a staged start too.
logger = logging.getLogger("kiro_crew.dashboard.chat_handlers")

#: Rows, total, has_more, the first row's position, and the newest prompt above it.
PageRead = tuple[list[dict], int, bool, int, "prompt_above.Found | None"]

#: ``_snapshot_slot_window``'s result: the rows before the window, and the window.
Window = tuple[int, list[dict]]


class PageParts(NamedTuple):
    """The route's own functions that compose a page, by the names it runs on.

    The route runs on the names of ``chat_handlers`` and, in a staged start, on those of
    ``first_stage_chat``, where the handlers are not loaded yet. So it passes them in.
    """

    window: Callable[[Any], Window]
    suffix: Callable[..., Any]
    compose: Callable[..., archived_prefix.Page]
    answered: Callable[[dict], bool]
    mismatch: type[Exception]


class CorpusUnreadable(Exception):
    """The transcript cannot be served as it is now: the route answers its retryable 503."""


class RowNotFound(Exception):
    """The chat shows no row that is the one the page is asked around: the route answers 404."""


class _FullReader(Exception):
    """Only the archive-including full reader can serve this page."""


class _Ask(NamedTuple):
    """The page a request asks for, in positions of the paging corpus.

    It ends at *before*, or has the row of *around* in its middle.
    """

    key: str
    before: int | None
    limit: int
    want_prompt: bool
    around: Around | None


class _Place(NamedTuple):
    """Where that page lies: it ends at *end*, in the corpus of *archived* rows and the live chain.

    *before* is the same place in the live chain. A page wholly in the archived rows reads only
    its own rows from the archive. The live chain is then read for its newest row alone, to
    place the total. Any other page has from the archive only its rows before the first live one.
    """

    archived: int
    end: int | None
    in_archive: bool
    before: int | None
    limit: int
    with_prompt: bool


def _place(
    conv_log: ConversationLog, ask: _Ask, window: Window, answered: Callable[[dict], bool]
) -> _Place:
    """Count *ask*'s archived rows and place its page. BLOCKING.

    A page in the live rows needs the COUNT of the archived rows before them, not the rows
    (``archived_prefix``). Raises :class:`_FullReader` when that is not known, and
    :class:`RowNotFound` when neither *window* nor a file has the row it is asked around.
    """
    try:
        archived = archived_prefix.count(conv_log, ask.key)
    except Exception as exc:
        logger.warning("rotated-archive read failed for %s", ask.key, exc_info=True)
        raise CorpusUnreadable from exc
    end = ask.before
    if ask.around is not None:
        archived = ask.around.place(conv_log, ask.key, archived, window, answered)
        if ask.around.missing:
            raise RowNotFound
        end = ask.around.before
    if archived is None:
        raise _FullReader
    if archived_prefix.in_archive(archived, end):
        return _Place(archived, end, True, None, 1, False)
    before = end - archived if end is not None and archived else end
    return _Place(archived, end, False, before, ask.limit, ask.want_prompt)


def _finish(
    conv_log: ConversationLog,
    ask: _Ask,
    place: _Place,
    page: archived_prefix.Page,
    revision: ChainRevision,
) -> PageRead:
    """*page*, read at *revision*, after the archived rows and with the prompt above it. BLOCKING."""
    plan = page[4]
    if plan is not None:
        # After the page's pinned reads: any failure costs the banner, never the page.
        found = slot_kept_rows.newest_prompt(conv_log, ask.key, revision, plan)
        page = (*page[:4], (found, 0, 0))
    try:
        settled = archived_prefix.settle(conv_log, ask.key, page, place.archived)
    except Exception as exc:
        logger.warning("rotated-archive re-probe failed for %s", ask.key, exc_info=True)
        raise CorpusUnreadable from exc
    if settled is not None and (place.in_archive or 0 < place.archived == settled[3]):
        # The settled page places the total; the page's rows before the first live one are
        # read by row offset from the archive. ``None`` (the archive moved, or an index
        # disagrees with its record) is the full reader's.
        live = [] if place.in_archive else settled[0]
        try:
            settled = archived_prefix.archive_page(
                conv_log,
                ask.key,
                settled,
                place.archived,
                before=place.archived if place.end is None else min(place.end, place.archived),
                limit=ask.limit - len(live),
                with_prompt=ask.want_prompt,
            )
        except (OSError, ValueError, RecursionError):
            logger.debug("archive page read fell back for %s", ask.key, exc_info=True)
            settled = None
        if settled is not None:
            settled = ([*settled[0], *live], *settled[1:])
    elif settled is not None and place.archived and place.end is None:
        archived_prefix.warm(conv_log, ask.key)
    if settled is None:
        raise _FullReader
    rows, total, has_more, start, plan = settled
    if ask.around is not None and not ask.around.is_on(rows, start):
        raise _FullReader
    return rows, total, has_more, start, None if plan is None else plan[0]


def _read_unloaded(
    conv_log: ConversationLog, ask: _Ask, answered: Callable[[dict], bool]
) -> PageRead | None:
    """The page of a row whose window has not loaded, straight from disk. BLOCKING.

    ``None`` when its rows need the window (``slot_window_tail.read_row_page``).
    """
    # Such a window holds no row that the files do not.
    place = _place(conv_log, ask, (0, []), answered)
    page = slot_window_tail.read_row_page(conv_log, ask.key, limit=place.limit, before=place.before)
    if page is None:
        return None
    # A raw disk row equals its display row here, so the durable scan reads the page's own
    # index space.
    plan = (
        (None, page.start, prompt_above.PROMPT_ABOVE_SCAN_ROWS)
        if place.with_prompt and page.has_more
        else None
    )
    return _finish(conv_log, ask, place, (*page[:4], plan), page.revision)


class _SlotRead:
    """One request's read of a slot whose window is loaded, attempt by attempt."""

    def __init__(
        self, conv_log: ConversationLog, slot: _ChatSlot, ask: _Ask, parts: PageParts
    ) -> None:
        self._log = conv_log
        self._slot = slot
        self._ask = ask
        self._parts = parts

    def _captured(self) -> tuple[Window, tuple[Any, ...]]:
        """The window, and what else moves when a row in it changes in place.

        On the event loop: no writer that runs there can land inside. An in-place edit
        marks the slot dirty, which moves the generation. Streamed text does not, so the
        newest row's own text is here too.
        """
        window = self._parts.window(self._slot)
        newest = window[1][-1].get("content") if window[1] else None
        return window, (getattr(self._slot, "_dirty_gen", 0), newest)

    def _compose(self, view: SlotView, window: Window, place: _Place, disk: Any) -> PageRead:
        page = self._parts.compose(
            self._log,
            self._slot,
            self._ask.key,
            limit=place.limit,
            before=place.before,
            snapshot=window,
            durable_prefix_count=view.durable_older,
            disk=disk,
            prompt_above=place.with_prompt,
            rotated=bool(place.archived),
            around=self._ask.around,
        )
        return _finish(self._log, self._ask, place, page, disk[0])

    def _read(self, view: SlotView, window: Window) -> tuple[_Place, Any, PageRead]:
        """The whole read in one hop: what it took from disk, and the page. BLOCKING."""
        place = _place(self._log, self._ask, window, self._parts.answered)
        disk = self._parts.suffix(
            self._log,
            self._slot,
            self._ask.key,
            snapshot=window,
            # The count the PAGE witness holds, so the read is measured against the
            # observation it is checked against.
            durable_prefix_count=view.durable_older,
            rotated=bool(place.archived),
        )
        return place, disk, self._compose(view, window, place, disk)

    async def attempt(self, view: SlotView) -> PageRead:
        """One attempt for :func:`~transcript_snapshot.read_consistent_transcript`."""
        try:
            first = self._captured()
            place, disk, page = await asyncio.to_thread(self._read, view, first[0])
            second = self._captured()
            if second == first:
                return page
            # A trim moved the prefix the read was cut at, and a row removed since is
            # still in the read: both go again.
            if second[0][0] != view.older or window_dropped_rows(first[0][1], second[0][1]):
                raise RetryRead
            return await asyncio.to_thread(self._compose, view, second[0], place, disk)
        except (
            ValueError,
            RecursionError,
            OversizedRecord,
            SplitlinesBoundaryRecord,
            self._parts.mismatch,
        ):
            # ``read_page``'s to answer -- and checked first, so an exception that is also
            # an OSError (``io.UnsupportedOperation``) meets the arm it would meet in one
            # ordered chain.
            raise
        except (TranscriptRevisionChanged, OSError) as exc:
            # Retryable: a concurrent write moved the revision or a transient read
            # failure. A bug propagates.
            last = view.attempt == SNAPSHOT_ATTEMPTS
            logger.log(
                logging.WARNING if last else logging.DEBUG,
                "bounded slot history read failed for %s (attempt %d/%d)%s",
                self._ask.key,
                view.attempt,
                SNAPSHOT_ATTEMPTS,
                "; falling back to the full reader" if last else "; retrying",
                exc_info=True,
            )
            raise RetryRead from exc


async def read_page(
    state: DashboardState,
    slot: _ChatSlot,
    key: str,
    *,
    before: int | None,
    limit: int,
    want_prompt: bool,
    parts: PageParts,
    around: Around | None = None,
) -> PageRead | None:
    """The page of *limit* rows of *slot*'s chat ending at *before* (``None``: the newest).

    With *around*, the page that has its row, whose place it then notes.

    ``None`` means the full reader serves it: the archived rows are not known, a row in it
    only that reader can frame, the slot kept moving inside every attempt, the row asked
    around is not where it was found, or the gateway keeps no transcripts. Raises
    :class:`CorpusUnreadable` when a read that could not be made must not look like an empty
    or a short chat, and :class:`RowNotFound` when the chat has no such row.
    """
    conv_log = state.conversation_log
    if conv_log is None:
        return None
    ask = _Ask(key, before, limit, want_prompt, around)
    try:
        # A sidebar row whose window has not loaded holds no rows in memory, so its page is
        # read straight from disk and the window stays unloaded: opening a restored tab
        # reads the page it shows, not its whole window. A chat that owes the "not saved"
        # row gets it with its window, so it loads.
        if getattr(slot, "window_pending", False) is True and not unsaved_notice.waits_for_rows(
            slot
        ):
            page = await asyncio.to_thread(_read_unloaded, conv_log, ask, parts.answered)
            # A load that landed during the read may have appended rows the page does not
            # hold; the read below reconciles them.
            if page is not None and getattr(slot, "window_pending", False) is True:
                return page
        reader = _SlotRead(conv_log, slot, ask, parts)
        return (await read_consistent_transcript(state, slot, PAGE, reader.attempt)).result
    except (_FullReader, SnapshotUnstable):
        return None
    except UnicodeDecodeError as exc:
        # Same posture as the full reader's strict text-mode read: undecodable transcript
        # bytes are not a page to serve.
        logger.warning("bounded slot history is not valid UTF-8 for %s", key, exc_info=True)
        raise CorpusUnreadable from exc
    except RecursionError as exc:
        # A row nested past the parser's depth is a corrupt corpus, not a page: the
        # unlimited path answers the same 503 for it.
        logger.warning("bounded slot history row exceeds JSON depth for %s", key, exc_info=True)
        raise CorpusUnreadable from exc
    except ValueError as exc:
        # ``json.loads`` refusing a row for a reason other than malformed JSON (an integer
        # literal past the interpreter's digit limit). Deterministic for the revision, and
        # the full reader raises the same error, so answer the 503 it would answer instead
        # of retrying toward it.
        logger.warning("bounded slot history row is not decodable for %s", key, exc_info=True)
        raise CorpusUnreadable from exc
    except (OversizedRecord, SplitlinesBoundaryRecord):
        # Deterministic: the same row is over the cap, or holds a boundary only the full
        # reader's splitlines() honours, on every attempt.
        logger.debug("bounded slot history hit an unframeable row for %s", key)
        return None
    except parts.mismatch:
        # Deterministic for this snapshot: the raw and durable prefix counters disagree
        # (mid-flush bookkeeping). The full reader reconciles against the whole corpus.
        logger.debug("bounded slot history prefix counters differ for %s", key)
        return None
