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
corpus when the count cannot place that page. :func:`page_reader` gives the history
search routes the paging corpus itself for every chat, so their row indexes are
the ones slot detail serves.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from kiro_crew.dashboard import prompt_above
from kiro_crew.dashboard.state import _TRANSIENT_ROLES
from kiro_crew.history_archive_text import rotated_row_count
from kiro_crew.history_projection import (
    ChainRevision,
    TranscriptPage,
    TranscriptRevisionChanged,
)
from kiro_crew.history_summaries import intent_archive_term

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


def warm(conv_log: ConversationLog, key: str) -> None:
    """Make ready for "load earlier" on *key*, a chat with archived rows. BLOCKING.

    Never raises: the read that needs the rows reports what is wrong with them.
    """
    from kiro_crew.history_archive_rows import warm_newest_offsets

    try:
        first = (conv_log.chained_keys(key) or [key])[0]
        warm_newest_offsets(conv_log._dir, conv_log._path(first).stem)
    except Exception:
        logger.debug("archive warm failed for %s", key, exc_info=True)


def is_opener_row(row: dict[str, Any]) -> bool:
    """Whether *row* is a prompt that opened a turn: not a steer, which joined a running one."""
    if row.get("role") != "user" or not prompt_above.is_prompt_row(row):
        return False
    meta = row.get("meta")
    return not (isinstance(meta, dict) and meta.get("steer"))


class RequestMarks(NamedTuple):
    """What a run of rows, read newest first, says of the request a Continue goes on with.

    Read down to the prompt that opened the turn, or through all of them without one.
    """

    #: A row in them is a Dashboard card's: its prompt, a steer, or the row of a further
    #: turn of its request (a late approval passed on).
    card: bool = False
    #: Whether the turn took no chat mode: the newest row that says so answers, else that
    #: prompt's author. ``None`` when nothing in them says.
    outside: bool | None = None
    #: The answer of the newest row of the crew's own (a loop's, a cron delivery's) that
    #: has one.
    crew: bool | None = None
    #: The prompt that opened the turn is among them.
    opened: bool = False
    #: That prompt was not found and may lie further up than was read.
    unknown: bool = False
    #: A prompt or a steer in them is an app's that may not run again on this session.
    app: bool = False
    #: The teammates whose words reached these rows' turn (``turn_sender.of_row``).
    senders: tuple[str, ...] = ()
    #: A row says a teammate's words reached it and nobody here can say whose.
    unnamed: bool = False
    #: A card mark in them is a page's, not an untrusted sender's (``card_send.is_sender_row``).
    page: bool = False

    def above(self, older: RequestMarks) -> RequestMarks:
        """These, completed from the marks of the rows before them."""
        if self.opened:
            return self
        from kiro_crew.shared_crew.turn_sender import merge

        return RequestMarks(
            self.card or older.card,
            older.outside if self.outside is None else self.outside,
            older.crew if self.crew is None else self.crew,
            older.opened,
            older.unknown,
            self.app or older.app,
            merge(self.senders, older.senders),
            self.unnamed or older.unnamed,
            self.page or older.page,
        )

    def is_card(self) -> bool:
        """Whether the request takes a card's limits: also when it cannot be found, unless
        the crew's own row opened the turn and says that it took the chat's mode."""
        return self.card or (self.unknown and self.crew is not False)

    def is_page(self) -> bool:
        """Whether a card's limits it takes (:meth:`is_card`) are a page's."""
        return self.page or (self.unknown and self.crew is not False)

    def is_outside(self) -> bool:
        """Whether the request takes an outside one's limits: also when nothing says."""
        return self.unknown if self.outside is None else self.outside


def request_marks(
    rows: Iterable[dict[str, Any]],
    owner_id: str,
    slot: Any,
    app_seen: threading.Event | None = None,
) -> RequestMarks:
    """:class:`RequestMarks` of *rows* of *slot*, newest first. Reads no further than it needs.

    Sets *app_seen* as soon as a row gives the ``app`` mark, for a caller whose read fails later.
    """
    from kiro_crew.dashboard import outside_text
    from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY, is_sender_row
    from kiro_crew.dashboard.crew_api_app_turn import app_row_replay_refused
    from kiro_crew.shared_crew import turn_sender

    card = page = app = unnamed = False
    outside: bool | None = None
    crew: bool | None = None
    senders: list[turn_sender.Senders] = []
    for row in rows:
        # Who the row's turn rested on, as *slot* remembers it (``turn_sender.note_row``).
        named = turn_sender.of_row(slot, row)
        unnamed = unnamed or named is None
        senders.append(named or ())
        user = row.get("role") == "user"
        if outside is None or (crew is None and not user):
            said = outside_text._said(row)
            outside = said if outside is None else outside
            crew = said if crew is None and not user else crew
        meta = row.get("meta")
        if isinstance(meta, dict) and meta.get(CARD_ORIGIN_META_KEY) is True:
            card, page = True, page or not is_sender_row(slot, row)
        if not user:
            continue
        app = app or app_row_replay_refused(slot, row)
        if app and app_seen is not None:
            app_seen.set()
        if is_opener_row(row):
            if outside is None:
                outside = outside_text._another_persons_row(row, owner_id)
            return RequestMarks(
                card, outside, crew, True, False, app, turn_sender.merge(*senders), unnamed, page
            )
    return RequestMarks(
        card, outside, crew, False, False, app, turn_sender.merge(*senders), unnamed, page
    )


async def continued_request_marks(
    conv_log: ConversationLog | None, slot: Any, owner_id: str, *, below_wakes: bool = False
) -> tuple[RequestMarks, bool]:
    """The marks of the request a Continue of *slot* goes on with (*below_wakes*:
    ``cut_turn.rows_to_continue``), and whether its older rows could not be read. The window answers alone when it holds the prompt that opened the turn.
    """
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.dashboard.cut_turn import rows_to_continue
    from kiro_crew.dashboard.restored_rows import chained_older

    turn = rows_to_continue(slot.messages, below_wakes=below_wakes)
    marks = request_marks(reversed(turn), owner_id, slot)
    # Not only with a count: an archive that could not be read on load counts no row.
    if marks.opened:
        return marks, False
    if conv_log is None:
        unread = bool(slot._disk_older_count or slot._disk_older_durable_count)
        return marks._replace(unknown=unread), unread
    app_seen = threading.Event()
    try:
        older = await asyncio.to_thread(
            older_request_marks,
            conv_log,
            slot_history_key(slot),
            chained_older(slot),
            owner_id,
            slot,
            dict(slot._disk_tab_files),
            app_seen,
        )
    except Exception:
        logger.warning("continue: older rows of %s unread", slot.key, exc_info=True)
        return marks._replace(unknown=True, app=marks.app or app_seen.is_set()), True
    return marks.above(older), False


def older_request_marks(
    conv_log: ConversationLog,
    key: str,
    before: int,
    owner_id: str,
    slot: Any,
    files: Mapping[tuple[str, str], bool],
    app_seen: threading.Event | None = None,
) -> RequestMarks:
    """The marks of the rows before a Continue's window, down to the prompt that opened its turn.

    The window starts at *key*'s chained live row *before* and holds no such prompt. A tab
    with no archive is read from its live rows, as far as ``PROMPT_ABOVE_SCAN_ROWS``; any
    other by :func:`_marks_before`. BLOCKING. Raises when the rows cannot be read as far
    as the answer, or when one of the tab's noted *files* is gone
    (``restored_rows.note_files``): a prompt found may then not be the one asked for. The
    caller takes every limit; *app_seen* (:func:`request_marks`) still says what was read.
    """
    from kiro_crew.dashboard import restored_rows
    from kiro_crew.history_archive_tail import live_or_archived, lost_archive

    live_seen = threading.Event()  # dropped when the ordered read replaces the live one

    def live() -> RequestMarks:
        marks = _live_marks_before(conv_log, key, before, owner_id, slot, live_seen)
        if lost_archive(conv_log, key, chained=True):
            return archived()  # none is left on disk, and the live rows are not the whole chat
        return marks

    def archived() -> RequestMarks:
        live_seen.clear()
        return _marks_before(conv_log, key, before, owner_id, slot, app_seen)

    try:
        marks = live_or_archived(conv_log, key, live, archived, chained=True)
    finally:
        if app_seen is not None and live_seen.is_set():
            app_seen.set()
    # Asked last, for a file that goes meanwhile.
    if restored_rows.file_gone(conv_log, key, files):
        raise OSError(f"a file of the tab of {key} is gone")
    return marks


class _KeptPages:
    """The pages *conv_log* reads for a prompt scan, their rows kept newest first."""

    def __init__(self, conv_log: ConversationLog) -> None:
        self._conv_log = conv_log
        self.rows: list[dict[str, Any]] = []

    def read_messages_chained_page(self, key: str, **page_args: Any) -> TranscriptPage:
        page = self._conv_log.read_messages_chained_page(key, **page_args)
        self.rows.extend(reversed(page.messages))
        return page


def _live_marks_before(
    conv_log: ConversationLog,
    key: str,
    before: int,
    owner_id: str,
    slot: Any,
    app_seen: threading.Event | None,
) -> RequestMarks:
    """:func:`older_request_marks` for a tab with no archive.

    The rows between the window and the prompt count too: the crew's own row that woke
    the chat, and a steer, which only joined the turn. BLOCKING.
    """
    from kiro_crew.dashboard import card_send

    # One read serves both: the card lookup's own pages hold the rows down to the prompt.
    pages = _KeptPages(conv_log)
    card = card_send.older_request_is_card(cast("ConversationLog", pages), key, before)
    marks = request_marks(pages.rows, owner_id, slot, app_seen)
    end = before - len(pages.rows)
    stop = max(0, before - prompt_above.PROMPT_ABOVE_SCAN_ROWS)
    while not marks.opened and end > stop:
        pages = _KeptPages(conv_log)
        found = prompt_above.newest_durable_prompt_before(
            cast("ConversationLog", pages), key, end, budget=end - stop
        )
        rows = pages.rows or ([found[1]] if found else [])
        if not rows:
            break
        marks = marks.above(request_marks(rows, owner_id, slot, app_seen))
        end -= len(rows)
    return marks._replace(
        card=marks.card or card is True,
        page=marks.page or (card is True and not marks.card),
        unknown=not marks.opened and stop > 0,
    )


def _marks_before(
    conv_log: ConversationLog,
    key: str,
    before: int,
    owner_id: str,
    slot: Any,
    app_seen: threading.Event | None,
) -> RequestMarks:
    """:func:`older_request_marks` for a tab with an archive.

    One walk in transcript order: each file's live rows, then its archive, then the
    file before it, and never past a gap. An archived prompt between the window's own
    rows counts too. BLOCKING. Raises ``OSError`` when the archive breaks before the
    prompt that opened the turn is found, or when the files keep changing under the read.
    """
    from kiro_crew.dashboard.card_send import CARD_ORIGIN_META_KEY
    from kiro_crew.dashboard.deny_override import OUTSIDE_TEXT_META_KEY
    from kiro_crew.history_archive_tail import newest_first, other_role
    from kiro_crew.history_schema import CHANNEL_ORIGIN_META_KEY
    from kiro_crew.shared_crew.turn_sender import TEAMMATE_WORDS_META_KEY

    user = frozenset({"user"})
    marks_read = (
        OUTSIDE_TEXT_META_KEY,
        CHANNEL_ORIGIN_META_KEY,
        CARD_ORIGIN_META_KEY,
        TEAMMATE_WORDS_META_KEY,
    )
    says = tuple(f'"{name}"'.encode() for name in marks_read)

    def silent(raw: bytes) -> bool:
        return other_role(raw, user) and not any(name in raw for name in says)

    def state() -> list[Any]:
        keys = conv_log.chained_keys(key) or [key]
        return [(k, conv_log._read_projection._file_stamp(conv_log._path(k))) for k in keys]

    for _attempt in range(3):
        # *before* and the total it is taken from hold for one state of the files.
        at = state()
        total = conv_log.read_messages_chained_page(key, limit=0).total
        marks, whole = newest_first(
            conv_log,
            key,
            lambda rows: request_marks(rows, owner_id, slot, app_seen),
            chained=True,
            skip=silent,
            pass_live=total - before,
            all_recorded=True,
        )
        if state() != at:
            continue
        if not (marks.opened or whole):
            raise OSError(f"archived rows of {key} could not be read")
        return marks._replace(unknown=not marks.opened)
    raise OSError(f"the transcript of {key} kept changing")


async def live_offset(
    conv_log: ConversationLog | None,
    slot: Any,
    key: str,
    live_total: int,
    page: list[dict],
    *,
    window_may_predate_rotation: bool,
    generation: int | None = None,
) -> int:
    """How far a resume page's cursor, counted in *slot*'s live rows, sits short of the corpus.

    The resume route builds its first page from the slot's window, while the
    client sends its cursor back to slot detail, which pages the corpus. Adding
    this to that page's ``next_before`` and ``total`` makes them the corpus
    positions slot detail serves. *live_total* is the page's own row total in
    live positions (``_disk_older_count`` plus the window), and *page* the rows
    it returns.

    :func:`count` answers it while its record vouches and the window's count was taken
    on the file's current rotation generation (*generation*, read with the
    ``_disk_older_count`` the caller built *live_total* from): a rotation since then,
    one that lands while a resume loads included, counted rows that *live_total*
    counts too. Any other window, or a count the record does not vouch for, is placed
    in the corpus slot detail's full reader serves. An open slot
    (*window_may_predate_rotation*) of several files is always placed there, since
    another file of its tab may have rotated since it loaded. 0 for a chat that never
    rotated, and when the archive cannot be read: a resume does not fail for a
    derived count.
    """
    try:
        archived = await asyncio.to_thread(count, conv_log, key)
        if archived == 0:
            return archived
        # The window is current when the count the caller read was re-based on the
        # file's own rotation generation (a save re-bases it after every rotation
        # it sees). The slot's own fields are not read here: a save may re-base
        # them after the caller built its cursor from the older count.
        if archived is not None and await asyncio.to_thread(
            _window_current, conv_log, key, generation, window_may_predate_rotation
        ):
            if conv_log is not None:
                await asyncio.to_thread(warm, conv_log, key)
            return archived
        return await _corpus_offset(conv_log, slot, key, live_total, page)
    except Exception:
        logger.warning("rotated-archive count failed for %s", key, exc_info=True)
        return 0


def _window_current(
    conv_log: ConversationLog | None, key: str, generation: int | None, opened_before: bool
) -> bool:
    """Whether a count taken on rotation *generation* is current for *key*'s file.

    A slot *opened_before* must be a chat of one file: :func:`count` reads the first
    chain member's archive, which another member's generation does not cover.
    """
    if conv_log is None or generation is None:
        return False
    if opened_before and len(conv_log.chained_keys(key) or [key]) != 1:
        return False
    return conv_log.rotation_generation(key) == generation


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
    # A tab of several files holds to this too, whichever of them rotated: a window
    # loaded since starts after the last archived row (``restored_rows.window_start``),
    # and a rotation under an open window moves its rows into the corpus's archived
    # part in place.
    if conv_log is None:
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
    conv_log: ConversationLog,
    key: str,
    page: Page,
    archived: int | None,
    *,
    total_only: bool = False,
) -> Page | None:
    """*page*, read from the live chain, at its place after *archived* rows; or ``None``.

    Counts again first. A rotation records its segment after it rewrites the
    live file, so a count that did not move says no rotation landed under the
    read, and one that did sends the request to the full reader.

    The page's prompt scan is finished here, in live-chain positions. ``None``
    as well when the page starts at the first live row (it may be short of rows
    the archive holds) or the scan ran out of live rows with budget left (the
    full reader's goes on into the archive). With *total_only* the caller serves
    none of the page's rows, so a page at the first live row stands too: one row
    larger than the rotation budget can be the whole live file.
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
    if (start == 0 and not total_only) or (
        plan is not None and found is None and start < prompt_above.PROMPT_ABOVE_SCAN_ROWS
    ):
        return None
    placed = found and (found[0] + archived, found[1])
    return rows, total + archived, True, start + archived, plan and (placed, 0, 0)


#: Rows :func:`archive_page` reads at a time while it looks for the prompt above a page.
_PROMPT_CHUNK_ROWS = 200


def in_archive(archived: int | None, before: int | None) -> bool:
    """Whether a page ending at *before* holds only archived rows, so :func:`archive_page` serves it."""
    return bool(archived) and before is not None and 0 < before <= (archived or 0)


async def archive_page(
    conv_log: ConversationLog,
    key: str,
    newest: Page,
    archived: int | None,
    *,
    before: int,
    limit: int,
    with_prompt: bool,
) -> Page | None:
    """The page of *limit* rows ending at *before*, read from the archive itself; or ``None``.

    *newest* is the chat's newest page as :func:`settle` placed it, read only for
    the corpus total, which counts the live rows and the unsaved tail the archive
    does not hold. Only the page's rows (and, *with_prompt*, the rows the prompt
    scan reads above it) are read, so a page deep in a long chat costs what a
    page of the live file costs. ``None`` sends the caller to the full reader:
    the record does not vouch for the archive, or a rotation landed under the read.
    """
    from kiro_crew.history_archive_rows import read_rotated_range

    start = max(0, before - limit)
    scan = with_prompt and start > 0

    def _read() -> tuple[list[dict], prompt_above.Found | None] | None:
        # The archived rows are the first chain member's (``count`` vouches for that).
        live = conv_log._path((conv_log.chained_keys(key) or [key])[0])
        rows = read_rotated_range(conv_log._dir, live, start, before)
        if rows is None:
            return None
        # Newest first, a chunk at a time, as the full reader's scan reads them:
        # a prompt is usually a few rows up, and a chunk costs what a page does.
        found: prompt_above.Found | None = None
        end = start if scan else 0
        stop = max(0, start - prompt_above.PROMPT_ABOVE_SCAN_ROWS)
        while found is None and end > stop:
            first = max(stop, end - _PROMPT_CHUNK_ROWS)
            above = read_rotated_range(conv_log._dir, live, first, end)
            if above is None:
                return None
            found = prompt_above.newest_prompt_in(above, first, budget=len(above))
            end = first
        return rows, found

    got = await asyncio.to_thread(_read)
    if got is None or await asyncio.to_thread(count, conv_log, key) != archived:
        return None
    rows, found = got
    return rows, newest[1], start > 0, start, (found, 0, 0) if scan else None


def page_reader(conv_log: ConversationLog | None) -> CorpusPages | None:
    """What a reader that indexes a chat's rows as slot detail does pages through. No IO.

    A :class:`CorpusPages` over *conv_log* for every chat, rotated or not: it takes
    :func:`count` per revision of the live chain, so a cache build queued before
    the chat's first rotation and run after it still indexes the rows slot detail
    shows, and every request and build index one corpus.
    """
    return None if conv_log is None else CorpusPages(conv_log)


class CorpusPages:
    """``read_messages_chained_page`` over a chat's paging corpus.

    The corpus is ``read_messages_chained_full``: each chain member's archived
    rows, then its live rows. A page that lies wholly in the live rows, and the
    ``limit=0`` probe, is read from the live chain and moved up by :func:`count`,
    counted once per revision of the live chain, as slot detail places its
    bounded pages. Any other page, or any page while the count is not known, is
    cut from one read of the whole corpus, kept for the revision it was read at.
    A rotation rewrites a live file, so it changes that revision; a retention
    sweep that removes a segment drops the chat's search cache first, and
    :meth:`archive_segments` names the segments for a token that must change
    with it. An instance may outlive its request in the cache build it queues,
    and serve both on two threads at once; each result it keeps is keyed by the
    live chain's revision.
    """

    def __init__(self, conv_log: ConversationLog) -> None:
        self._log = conv_log
        self._dir = conv_log._dir
        self._counted: tuple[str, ChainRevision, int | None] | None = None
        self._held: tuple[str, ChainRevision, list[dict]] | None = None

    def chained_keys(self, key: str) -> list[str]:
        return self._log.chained_keys(key)

    def rotation_generation(self, key: str) -> int:
        return self._log.rotation_generation(key)

    def delete_in_flight(self, key: str) -> bool:
        return self._log.delete_in_flight(key)

    def archive_segments(self, key: str) -> list[str]:
        """The ``rotate`` segment names of *key*'s chain; ``OSError`` when unlisted."""
        return intent_archive_term(self._log, key)

    def read_messages(self, key: str) -> list[dict]:
        """The corpus, for the display floor's hidden-row count (``_hidden_row_count``)."""
        return self._corpus(key, pinned=False)[1]

    def read_messages_chained_page(
        self,
        key: str,
        *,
        limit: int,
        before: int | None = None,
        expected_revision: ChainRevision | None = None,
    ) -> TranscriptPage:
        revision, archived = self._count(key)
        if archived is not None and not reaches(archived, before, limit):
            live = self._log.read_messages_chained_page(
                key,
                limit=limit,
                before=None if before is None else before - archived,
                expected_revision=expected_revision,
            )
            # A page from the first live row may be short of rows the archive holds.
            if live.revision == revision and (live.next_before > 0 or not archived):
                start = live.next_before + archived
                return TranscriptPage(
                    live.messages, live.total + archived, start, start > 0, revision
                )
        revision, rows = self._corpus(key, pinned=expected_revision is not None)
        if expected_revision is not None and revision != expected_revision:
            raise TranscriptRevisionChanged(f"{key} changed between two pages")
        total = len(rows)
        end = total if before is None else max(0, min(before, total))
        start = max(0, end - limit)
        return TranscriptPage(rows[start:end], total, start, start > 0, revision)

    def _count(self, key: str) -> tuple[ChainRevision, int | None]:
        """The live chain's revision and :func:`count` at it; ``OSError`` when unlisted."""
        revision = self._log.read_messages_chained_page(key, limit=0).revision
        counted = self._counted
        if counted is None or counted[:2] != (key, revision):
            counted = (key, revision, count(self._log, key))
            self._counted = counted
        return revision, counted[2]

    def _corpus(self, key: str, *, pinned: bool = True) -> tuple[ChainRevision, list[dict]]:
        """The whole corpus and the revision it was read at. A write during the read
        fails a *pinned* read; an unpinned one takes the rows and keeps none."""
        revision = self._log.read_messages_chained_page(key, limit=0).revision
        held = self._held
        if held is None or held[:2] != (key, revision):
            rows = self._log.read_messages_chained_full(key)
            if self._log.read_messages_chained_page(key, limit=0).revision != revision:
                if pinned:
                    raise TranscriptRevisionChanged(f"{key} changed while its corpus was read")
                return revision, rows
            held = (key, revision, rows)
            self._held = held
        return held[1], held[2]
