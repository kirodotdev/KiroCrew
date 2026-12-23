"""The newest prompt above a transcript page, for the chat's pinned-prompt banner.

The banner shows the newest prompt the person typed above the fold
(``website/src/utils/pinnedPrompt.ts``, ``isPromptMessage``). A long transcript's
newest page can hold none: a babysit loop writes hundreds of nudge, tool and reply
rows after one typed prompt. A slot-detail read that asks for it
(``prompt_above=1``) carries that prompt beside the page, so the banner has it on
the first load instead of after the reader pages older history in.

The scan stops at the first prompt and reads at most ``PROMPT_ABOVE_SCAN_ROWS``
rows above the page: measured on the longest dashboard transcript on a dev host
(75,956 rows, prompt 8,957 rows above the page), the disk part took 89 ms.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING, Any, NamedTuple

from kiro_crew.dashboard.system_notices import is_subagent_completion_row
from kiro_crew.history_archive_text import rotated_row_count, rotated_rows_newest_first

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog

logger = logging.getLogger(__name__)

#: Rows above the page the scan reads before it gives up (the banner then waits
#: for older pages, as it did before).
PROMPT_ABOVE_SCAN_ROWS = 10_000
#: Rows per durable page read while scanning older rows.
_SCAN_PAGE_ROWS = 250
#: A rotation keeps its file's newest 200 rows, or as many as fit 10 MB. So no archive gap
#: is within this many rows of the end that print to this many characters (JSON escapes
#: one in at most 12 bytes).
_NO_GAP_ROWS = 50
_NO_GAP_CHARS = 800_000

#: ``(corpus index, row)`` of the prompt found.
Found = tuple[int, dict[str, Any]]


def is_prompt_row(row: object) -> bool:
    """Twin of ``isPromptMessage``: a ``user`` row the person typed.

    Not a sub-agent completion persisted under ``user`` in older scrollback, and
    not a steer they took back.
    """
    if not isinstance(row, dict) or row.get("role") != "user":
        return False
    meta = row.get("meta")
    if isinstance(meta, dict) and meta.get("steerState") == "retracted":
        return False
    return not is_subagent_completion_row(row.get("content"), meta)


def is_opener_row(row: dict[str, Any]) -> bool:
    """Whether *row* is a prompt that opened a turn: not a steer, which joined a running one."""
    if row.get("role") != "user":
        return False
    meta = row.get("meta")
    return not (isinstance(meta, dict) and meta.get("steer")) and is_prompt_row(row)


def newest_prompt_in(rows: list[dict], first_index: int, *, budget: int) -> Found | None:
    """The newest prompt among *rows*, reading at most *budget* of them from the end.

    *first_index* is the corpus index of ``rows[0]``.
    """
    stop = max(0, len(rows) - max(0, budget))
    for i in range(len(rows) - 1, stop - 1, -1):
        if is_prompt_row(rows[i]):
            return first_index + i, rows[i]
    return None


def _pages_before(
    conv_log: ConversationLog, key: str, end: int, stop: int
) -> Iterator[tuple[int, list[dict]]]:
    """*key*'s durable rows ``[stop, end)`` as ``(first index, rows)`` pages, newest first.
    BLOCKING."""
    while end > stop:
        rows = conv_log.read_messages_chained_page(
            key, limit=min(_SCAN_PAGE_ROWS, end - stop), before=end
        ).messages
        if not rows:
            return
        end -= len(rows)
        yield end, rows


def newest_durable_prompt_before(
    conv_log: ConversationLog, key: str, before: int, *, budget: int
) -> Found | None:
    """The newest prompt among *key*'s durable rows ``[0, before)``. BLOCKING.

    Reads one page of ``_SCAN_PAGE_ROWS`` at a time, newest first, and stops at
    the first prompt or after *budget* rows.
    """
    for start, rows in _pages_before(conv_log, key, before, max(0, before - max(0, budget))):
        found = newest_prompt_in(rows, start, budget=len(rows))
        if found is not None:
            return found
    return None


def _rotations(conv_log: ConversationLog, member: str) -> int:
    """How many size rotations moved rows of transcript *member* into the archive; 0 for
    none. An upper bound: the counter also moves when a save rewrites the file. BLOCKING."""
    if conv_log.get_metadata(member).get("rotated_at"):
        return max(1, conv_log.rotation_generation(member))
    path = conv_log._path(member)
    return int(rotated_row_count(conv_log._dir, path.stem, path) != 0)


def _rows_since_gap(conv_log: ConversationLog, key: str) -> int | None:
    """How many of *key*'s chained live rows came after the newest archive gap between
    two of its transcripts; None when there is no such gap. BLOCKING."""
    since = 0
    for member in reversed(conv_log.chained_keys(key)[1:]):
        since += len(conv_log.read_messages(member))
        if _rotations(conv_log, member):
            return since
    return None


def _rows_before(
    conv_log: ConversationLog, key: str, before: int | None
) -> Iterator[dict[str, Any] | None]:
    """*key*'s saved rows above its chained live row *before* (None: all), newest first.

    Each transcript's live rows, then its archived ones, then the transcript before it. A
    None ends the rows where an archive cannot be read: nothing above it is given. BLOCKING.
    """
    members = conv_log.chained_keys(key) or [key]
    rotations = {member: _rotations(conv_log, member) for member in members}
    start = conv_log.read_messages_chained_page(key, limit=0).total
    end = start if before is None else before
    if not any(rotations.values()):
        for _start, page in _pages_before(conv_log, key, end, 0):
            yield from reversed(page)
        return
    for member in reversed(members):
        live = conv_log.read_messages(member)
        start -= len(live)
        yield from reversed(live[: max(0, end - start)])
        if rotations[member]:
            try:
                yield from rotated_rows_newest_first(
                    conv_log._dir, conv_log._path(member), rotations[member]
                )
            except OSError:
                logger.warning("continue: archived rows of %s unread", member, exc_info=True)
                yield None
                return


def _request_rows_before(
    conv_log: ConversationLog, key: str, before: int | None
) -> list[dict[str, Any] | None]:
    """:func:`_rows_before` down to the prompt that opened a turn, newest first.

    Tool rows are left out: they open no turn and carry no mark. Ends at that prompt, or
    at the chat's first row when none opened a turn. ``None`` comes last when the prompt
    cannot be reached: it is more than ``PROMPT_ABOVE_SCAN_ROWS`` rows up, or above an
    archive that cannot be read. BLOCKING. Raises ``OSError`` when the files keep changing.
    """

    def state() -> list[Any]:
        return [
            (member, conv_log._read_projection._file_stamp(conv_log._path(member)))
            for member in conv_log.chained_keys(key) or [key]
        ]

    for _attempt in range(3):
        at = state()
        rows: list[dict[str, Any] | None] = []
        for read, row in enumerate(_rows_before(conv_log, key, before)):
            if row is None or read >= PROMPT_ABOVE_SCAN_ROWS:
                rows.append(None)
                break
            if row.get("role") == "tool":
                continue
            rows.append(row)
            if is_opener_row(row):
                break
        if state() == at:
            return rows
    raise OSError(f"the transcript of {key} kept changing")


class RowsAbove(NamedTuple):
    """What a Continue needs besides its window to see its whole request."""

    #: How many of the window's newest rows count; None for all of them. The rest are
    #: above rows that a rotation inside the chain moved to the archive.
    since: int | None = None
    #: The saved rows above them, oldest first, when the window does not hold the prompt
    #: that opened its newest turn. None comes first when that prompt cannot be found.
    rows: Sequence[dict[str, Any] | None] = ()
    #: The saved rows could not be read.
    unread: bool = False


#: The window itself holds the whole request.
IN_WINDOW = RowsAbove()


def request_in_window(window: list[Any]) -> list[Any]:
    """The rows of *window* from the newest prompt that opened a turn on, oldest first, but
    the tool rows, which carry no mark. Every other row when it holds no such prompt."""
    rows = []
    for row in reversed(window):
        role = row.get("role")
        if role == "tool":
            continue
        rows.append(row)
        if role == "user" and is_opener_row(row):
            break
    return rows[::-1]


async def rows_above_window(
    conv_log: ConversationLog | None, key: str, slot: Any, request: list[Any]
) -> RowsAbove:
    """The :class:`RowsAbove` of *slot*'s window, whose own answer is *request*
    (:func:`request_in_window`). *key* is the slot's transcript."""
    window, before = slot.messages, getattr(slot, "_disk_older_count", 0)
    depth = None
    if request and is_opener_row(request[0]):
        index = None if conv_log is None else conv_log._tab_id_index
        # No gap lies between the live rows of a tab known to have one transcript.
        if conv_log is None or (index is not None and len(index.get(slot._tab_id, ())) <= 1):
            return IN_WINDOW
        depth = next(i for i, row in enumerate(reversed(window)) if is_opener_row(row))
        if (
            index is None  # not listed yet, and listing it reads files
            and depth < _NO_GAP_ROWS
            and len(repr(window[-1 - depth :])) < _NO_GAP_CHARS
        ):
            return IN_WINDOW
    if conv_log is None:
        return RowsAbove(None, [None], True) if before else RowsAbove()

    def read() -> RowsAbove:
        since = _rows_since_gap(conv_log, key)
        if depth is not None and (since is None or depth < since):
            return IN_WINDOW
        if since is not None and since >= len(window):
            since = None
        start = before if since is None else None
        try:
            return RowsAbove(since, _request_rows_before(conv_log, key, start)[::-1])
        except Exception:
            logger.warning("continue: older rows of %s unread", key, exc_info=True)
            return RowsAbove(since, [None], True)

    try:
        return await asyncio.to_thread(read)
    except Exception:
        logger.warning("continue: the archive of %s is unread", key, exc_info=True)
        return RowsAbove(0, [None], True)


def request_rows(window: list[Any], above: RowsAbove) -> list[dict[str, Any] | None]:
    """The rows that hold the request a Continue of *window* runs again, oldest first,
    but the tool rows. A None marks where the read ended before the prompt that opened
    the turn."""
    if above is IN_WINDOW:
        return request_in_window(window)
    skip = 0 if above.since is None else max(0, len(window) - above.since)
    return [*above.rows, *request_in_window(window[skip:])]


def scan_durable(conv_log: ConversationLog, key: str, before: int, *, budget: int) -> Found | None:
    """:func:`newest_durable_prompt_before`, where any read failure means None. BLOCKING.

    The scan reads rows the page itself does not, after the page was read, so a
    row the reader cannot decode there, or a rewrite that lands meanwhile, must
    cost the banner its fallback, never the page.
    """
    try:
        return newest_durable_prompt_before(conv_log, key, before, budget=budget)
    except Exception:  # noqa: BLE001 -- see the docstring
        logger.debug("prompt-above scan stopped for %s", key, exc_info=True)
        return None


def render_prompt_above(
    found: Found | None, running: bool, *, live_child: str, workspace: str | None
) -> dict[str, Any] | None:
    """``{"index", "message"}`` for the response, the row rendered as page rows are.

    None when there is no prompt or the row renders as nothing.
    """
    if found is None:
        return None
    # Imported here: wire_render pulls in the chat display stack.
    from kiro_crew.dashboard import wire_render

    index, row = found
    fragments, _identities = wire_render.prepare_message_rows(
        [row], running, live_child=live_child, workspace=workspace, use_memo=False
    )
    fragment = fragments[0] if fragments else None
    if fragment is None:
        return None
    return {"index": index, "message": json.loads(fragment)}


#: What a page read leaves for the scan: the prompt it already found in rows it
#: holds, else where the durable scan starts (exclusive) and its remaining row budget.
ScanPlan = tuple["Found | None", int, int]


def composed_scan_plan(*, suffix: list[dict], prefix_total: int, before: int) -> ScanPlan:
    """The scan above *before* in a page composed of a durable prefix and a window.

    *suffix* holds the composed rows from corpus index *prefix_total* on (the
    resident window merged with its unflushed tail and collapsed), already in
    memory, so they are scanned here. Rows below *prefix_total* are left to
    :func:`finish_scan`, which runs after the page's consistent read: a disk
    scan inside it would lengthen every attempt of a busy slot's read.
    """
    budget = PROMPT_ABOVE_SCAN_ROWS
    in_suffix = max(0, before - prefix_total)
    if in_suffix:
        rows = suffix[: min(in_suffix, len(suffix))]
        found = newest_prompt_in(rows, prefix_total, budget=budget)
        if found is not None:
            return found, 0, 0
        budget -= len(rows)
    return None, min(before, prefix_total), budget


def finish_scan(conv_log: ConversationLog, key: str, plan: ScanPlan) -> Found | None:
    """Run what *plan* left: the durable rows below its start. BLOCKING.

    Not pinned to the page's revision: an append, which a busy slot makes every
    turn, does not move durable rows older than the window. A rewrite that does
    can make this answer stale for one read, and the next read asks again.
    """
    found, prefix_end, budget = plan
    if found is not None or prefix_end <= 0 or budget <= 0:
        return found
    return scan_durable(conv_log, key, prefix_end, budget=budget)


def needs_disk(plan: ScanPlan) -> bool:
    """Whether :func:`finish_scan` would read the transcript, so it runs off the loop."""
    return plan[0] is None and plan[1] > 0 and plan[2] > 0
