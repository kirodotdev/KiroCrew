"""A slot-detail page around one row: ``GET /api/chat/slots/{slot}?around=<id>``.

A reader who follows a link or opens a search hit knows a row by its id, not by its position.
The answer is the page that ends half a page after that row, the same page that ``before`` gives
for that end. :class:`Around` finds the end and checks that the page has the row; every other
step of the read is the handler's own (``chat_api.slot_detail``).

**What can be found.** A row that this chat shows this reader, and no other. The handler decides
the access to the chat first, the search reads that chat's rows alone, and a row behind the
chat's display floor gets the answer of a row that is not there (:meth:`Around.not_found`). The
id and the time are only compared with what the rows hold.

**How.** The window in memory is asked first, then the files on disk, newest first
(:mod:`kiro_crew.history_row_find`). Rows can come, go and move between that and the read of the
page, so the position is a guess until the page is there. :meth:`Around.before_in` corrects it
from the rows the page is cut from, and a page without the row is not served
(:meth:`Around.is_on`): the handler's full reader then looks for it in all rows
(:meth:`Around.before_among`), as it does when the files could not be searched.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew import history_row_find
from kiro_crew.dashboard.archived_prefix import count
from kiro_crew.dashboard.chat_utils import _UNOWED_WINDOW_ROLES, _collapse_wire_rows
from kiro_crew.dashboard.slot_ownership import slot_not_found
from kiro_crew.dashboard.state import row_mid
from kiro_crew.history_row_find import FileMoved, Wanted

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog

logger = logging.getLogger(__name__)

#: Longest ``around`` and ``around_ts``, in characters.
MAX_CHARS = 200
#: Query parameters that name a place of their own.
_OTHER_PLACES = ("before", "cursor", "from", "since", "digest")
#: Times the files are searched again when they moved under the search.
_ATTEMPTS = 3


class AroundQueryError(ValueError):
    """A query that names no row; the handler answers 400."""


class Around:
    """One row that a page is asked around: what is known of it, and where it was found."""

    def __init__(self, mid: str, ts: str, limit: int, identity: str = "") -> None:
        #: What tells the row, the first of them that a row fits: both names, since two rows can
        #: have one id, then the newest with the id, then the oldest with the time. A page sends
        #: a reply that is still being written without its time.
        self._ways: list[Wanted] = []
        if mid and ts:
            self._ways.append(
                Wanted(mid, lambda row: row_mid(row) == mid and row.get("ts") == ts, newest=True)
            )
        if mid:
            self._ways.append(Wanted(mid, lambda row: row_mid(row) == mid, newest=True))
        if ts:
            self._ways.append(
                Wanted(
                    ts,
                    lambda row: row.get("ts") == ts and row.get("role") != "chunk",
                    newest=False,
                )
            )
        #: The one of them that found it.
        self._way = self._ways[0]
        self._half = (limit + 1) // 2
        self._identity = identity
        #: Where the page ends, as the query parameter ``before`` counts.
        self.before = 0
        #: Where the row is, counted as ``next_before`` is. -1 while no page has it.
        self.index = -1
        #: No row of the chat is the one.
        self.missing = False

    @classmethod
    def asked(cls, query: Mapping[str, str], limit: int) -> Around:
        """The row that *query*, which has ``around`` or ``around_ts``, names."""
        mid, ts = query.get("around", ""), query.get("around_ts", "")
        if not (mid or ts):
            raise AroundQueryError("around and around_ts are both empty")
        if max(len(mid), len(ts)) > MAX_CHARS:
            raise AroundQueryError(f"around and around_ts take at most {MAX_CHARS} characters")
        if any(name in query for name in _OTHER_PLACES):
            raise AroundQueryError("around cannot be used with " + ", ".join(_OTHER_PLACES))
        return cls(mid, ts, limit, query.get("identity", ""))

    def place(
        self,
        log: ConversationLog | None,
        key: str,
        archived: int | None,
        window: tuple[int, list[dict]],
        answered: Callable[[dict], bool],
    ) -> int | None:
        """Look for the row, and note :attr:`before` or that it is :attr:`missing`. BLOCKING.

        *archived* rows come before the live ones (``archived_prefix.count``), and *window* is
        the slot's (``_snapshot_slot_window``), in which *answered* tells the permission cards
        that no page shows. Returns *archived*, or None when only the full reader can tell.
        """
        if log is None or archived is None:
            return archived
        older, rows = window
        shown = _collapse_wire_rows(
            [
                row
                for row in rows
                if row.get("role", "assistant") not in _UNOWED_WINDOW_ROLES and not answered(row)
            ]
        )
        for _ in range(_ATTEMPTS):
            try:
                at = None
                for way in self._ways:
                    at = _search(log, key, way, archived, archived + older, shown)
                    if at is not None:
                        self._way = way
                        break
                if at is None and count(log, key) != archived:
                    return None  # a rotation took rows past the search
            except FileMoved:
                continue
            except Exception:  # noqa: BLE001 -- the full reader is the authority; let it answer
                logger.debug("search for a row of %s failed", key, exc_info=True)
                return None
            self.missing = at is None
            self.before = 0 if at is None else at + self._half
            return archived
        return None

    def before_in(self, rows: Sequence[dict], first: int, before: int) -> int:
        """*before*, corrected by where the row is in *rows*, which are all from *first* on."""
        if not self._way.newest and before - self._half < first:
            return before  # the oldest of several is wanted, and it comes before these
        at = _position(rows, self._way)
        return before if at is None else first + at + self._half

    def before_among(self, rows: Sequence[dict]) -> int:
        """Where the page ends when *rows* are all rows of the chat. 0 when none is the one."""
        for way in self._ways:
            self._way = way
            if self.is_on(rows, 0):
                return self.index + self._half
        return 0

    def is_on(self, rows: Sequence[dict], first: int) -> bool:
        """Whether the row is in *rows*, which start at *first*. Notes its :attr:`index`."""
        at = _position(rows, self._way)
        self.index = -1 if at is None else first + at
        return at is not None

    def fit(
        self, fragments: Sequence[str | None], first: int, budget: int
    ) -> tuple[list[str | None], int]:
        """What of a page to send, and how many of its rows are left out before that.

        *fragments* are the page's rows as JSON, from *first* on, None for one that shows
        nothing. Past *budget* bytes the end that is further from the row gives its rows up,
        and the row itself is always sent. A reader finds it by counting from the first row
        it got, so the page starts after the last row before it that shows nothing.
        """
        at = self.index - first
        start = max((i + 1 for i in range(at) if fragments[i] is None), default=0)
        end = len(fragments)
        size = sum(len(text) + 2 for text in fragments[start:end] if text is not None)
        while size > budget and end - start > 1:
            if end - 1 - at >= at - start:
                end -= 1
                text = fragments[end]
            else:
                text = fragments[start]
                start += 1
            size -= 0 if text is None else len(text) + 2
        return list(fragments[start:end]), start

    def not_found(self, slot: Any) -> web.Response:
        """The answer for a row that is not there, and for one that the chat does not show."""
        if self._identity:
            from kiro_crew.dashboard.desktop_agent_sessions import slot_identity

            if slot_identity(slot) != self._identity:
                return slot_not_found()  # the chat is not the one that the link names
        return web.json_response(
            {"error": "message not found", "code": "message_not_found"}, status=404
        )


def _search(
    log: ConversationLog, key: str, way: Wanted, archived: int, older: int, shown: list[dict]
) -> int | None:
    """Where the row is among all rows of *key*'s chat, of which *shown* are those from *older* on."""

    def in_window() -> int | None:
        at = _position(shown, way)
        return None if at is None else older + at

    def in_live_files() -> int | None:
        at = history_row_find.in_live_files(log, key, way)
        return None if at is None else archived + at

    def in_archive() -> int | None:
        if not archived:
            return None
        first = (log.chained_keys(key) or [key])[0]
        return history_row_find.in_archive(log._dir, log._path(first), way)

    newest_first = [in_window, in_live_files, in_archive]
    for part in newest_first if way.newest else reversed(newest_first):
        at = part()
        if at is not None:
            return at
    return None


def _position(rows: Sequence[dict], wanted: Wanted) -> int | None:
    """Where in *rows* the row *wanted* is."""
    places = range(len(rows))
    for at in reversed(places) if wanted.newest else places:
        if wanted.is_it(rows[at]):
            return at
    return None
