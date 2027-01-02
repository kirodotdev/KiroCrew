"""How much of the session store one session search read, and how to say it.

A content search scores one scan window of sessions (``session.search_scan_window``
of them, newest first). Window 0 is the newest sessions; window N is the N-th
window past them, which a caller asks for to search older sessions. The rows a
search returns carry the counts in :class:`SearchRows`, and the helpers here turn
them into the coverage the surfaces report. :mod:`kiro_crew.history_search`
re-exports the names its callers read from it.
"""

from __future__ import annotations

from collections.abc import Iterable


class SearchRows(list[dict]):
    """A session search's rows, and how much of the store the search read.

    *eligible* counts every session the query could have reached in the list the
    windows slice. *start* is how many of those sessions, newest first, precede
    the scored window (``0`` for the newest window), and *searched* is where the
    window ends: ``start`` plus *size*, the scan window's size, capped at
    *eligible*. Window N is sessions ``start`` to ``searched`` of that list, so
    the windows follow on from one another with no session left between them.
    For a caller that drops incognito and temporary rows (``visible_only``) the
    list holds visible sessions alone, so no count depends on how many private
    sessions exist; the owner's search counts every session. A search restricted
    by *keys* has no older window, so its counts are informational only.
    ``searched < eligible`` means sessions older than the window are left, so one of
    them may also match. *searched* and *eligible* are ``0`` when the count is not
    known (a search restricted by *keys* alone judges only the window's sessions;
    one that is also ``title:``-scoped counts the caller's own visible title
    matches).

    *semantic*, when the meaning leg answered, is ``{"complete": bool}``: whether every
    visible session in the scan window has every chunk embedded (RFC
    ``rfc-session-semantic-search`` 8.3 and 12). ``None`` otherwise. It carries no
    count: beside *searched*, the scan window's size, a count of visible window
    sessions would give away how many private sessions the window holds.

    *held* names the matching sessions a caller dropped because another writer held
    their transcript's lock, so it can say that they were not read.
    """

    def __init__(
        self,
        rows: Iterable[dict] = (),
        *,
        searched: int = 0,
        eligible: int = 0,
        semantic: dict[str, bool] | None = None,
        start: int = 0,
        size: int = 0,
    ):
        super().__init__(rows)
        self.searched = searched
        self.eligible = eligible
        self.semantic = semantic
        self.held: list[str] = []
        self.start = start
        self.size = size

    def copy_rows(self) -> "SearchRows":
        """A copy with its own row dicts, keeping the counts."""
        return SearchRows(
            (dict(row) for row in self),
            searched=self.searched,
            eligible=self.eligible,
            semantic=dict(self.semantic) if self.semantic is not None else None,
            start=self.start,
            size=self.size,
        )


def search_coverage(rows: object) -> tuple[int, int] | None:
    """``(searched, eligible)`` when the scan window cut *rows*' search short, else ``None``."""
    if isinstance(rows, SearchRows) and 0 <= rows.searched < rows.eligible:
        return rows.searched, rows.eligible
    return None


def search_scan(rows: object) -> dict[str, int] | None:
    """The ``scan`` block a search reply carries, or ``None`` when it carries none.

    ``{"start", "searched", "total"}`` while sessions older than the window are
    left, and for an older window (``start > 0``) also once none are, so the page
    can label the range it read. Every number is one :class:`SearchRows` already
    reports, so for a ``visible_only`` search the block says nothing about
    private sessions.
    """
    if not isinstance(rows, SearchRows):
        return None
    if rows.eligible <= 0 and rows.start <= 0:
        return None
    if search_coverage(rows) is None and rows.start <= 0:
        return None
    return {"start": rows.start, "searched": rows.searched, "total": rows.eligible}


def next_search_window(rows: object) -> int | None:
    """The window index that searches the sessions just older than *rows*', or ``None``."""
    if not isinstance(rows, SearchRows) or rows.size <= 0 or search_coverage(rows) is None:
        return None
    return rows.start // rows.size + 1


def search_coverage_note(rows: object) -> str:
    """One plain-English line saying how much of the store *rows*' search read, or ``""``.

    Empty for the newest window when it read every eligible session.
    """
    if not isinstance(rows, SearchRows):
        return ""
    if rows.start > 0 and rows.eligible > 0:
        if rows.start >= rows.eligible:
            return f"There are only {rows.eligible:,} sessions; no session is that old."
        tail = (
            "older sessions were not searched."
            if search_coverage(rows) is not None
            else "no older sessions remain."
        )
        return (
            f"Searched sessions {rows.start + 1:,} to {rows.searched:,} of "
            f"{rows.eligible:,}, newest first; {tail}"
        )
    coverage = search_coverage(rows)
    if coverage is None:
        return ""
    searched, eligible = coverage
    return (
        f"Searched the {searched:,} most recent of {eligible:,} sessions; "
        "older sessions were not searched."
    )


def search_window_hint(rows: object) -> str:
    """How to search the next older window after *rows*, or ``""`` when none is left."""
    window = next_search_window(rows)
    if window is None or not isinstance(rows, SearchRows):
        return ""
    count = min(rows.size, rows.eligible - rows.searched)
    noun = "session" if count == 1 else "sessions"
    return (
        f"To search older sessions (the next {count:,} {noun}), "
        f"call again with window={window}."
    )


def semantic_incomplete(rows: object) -> bool:
    """Whether the meaning index behind *rows* answered while still being built."""
    semantic = rows.semantic if isinstance(rows, SearchRows) else None
    return semantic is not None and semantic.get("complete") is False


def semantic_coverage_note(rows: object) -> str:
    """One line saying the meaning index is still being built, or ``""`` once it is complete."""
    if not semantic_incomplete(rows):
        return ""
    return "Meaning search is still indexing some sessions."
