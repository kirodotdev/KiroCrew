"""The newest prompt above a transcript page, for the chat's pinned-prompt banner.

The banner shows the newest prompt the person typed above the fold
(``website/src/utils/pinnedPrompt.ts``, ``isPromptMessage``). A long transcript's
newest page can hold none: a babysit loop writes hundreds of nudge, tool and reply
rows after one typed prompt. A slot-detail read that asks for it
(``prompt_above=1``) carries that prompt beside the page, so the banner has it on
the first load instead of after the reader pages older history in.

The scan stops at the first prompt and looks at most ``PROMPT_ABOVE_SCAN_ROWS`` rows
above the page.

In the chat's files it goes by their row index (:mod:`kiro_crew.history_indexed_file`), a
stride of rows at a time. Only a line whose bytes can be a prompt is decoded, and what was
found in a whole stride is kept (``history_cache._StrideFinds``), so the next page of the chat
reads the prompt and little more. A stride is kept while nobody but this process writes the
file, as :mod:`kiro_crew.history_line_writes` can tell: appended rows come after it, and a new
first line only moves it. Any other write, by a writer of this process that reports nothing,
by another process or by an editor, ends that chain and the strides with it. The row is read
and judged again each time, so a kept place never vouches for what is there.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

from kiro_crew import history_indexed_file
from kiro_crew.dashboard.chat_utils_injected_rows import KAS_MARKER_META_KEY
from kiro_crew.dashboard.system_notices import is_subagent_completion_row
from kiro_crew.history_archive_tail import other_role
from kiro_crew.history_cache import _StrideFinds
from kiro_crew.history_indexed_file import FileMoved, IndexedFile, Line

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog

logger = logging.getLogger(__name__)

#: Rows above the page the scan reads before it gives up (the banner then waits
#: for older pages, as it did before).
PROMPT_ABOVE_SCAN_ROWS = 10_000
#: Rows per durable page where the scan goes page by page.
_SCAN_PAGE_ROWS = 250

#: The roles :func:`is_prompt_row` takes.
_PROMPT_ROLES = frozenset({"user"})

#: ``(corpus index, row)`` of the prompt found.
Found = tuple[int, dict[str, Any]]


def is_prompt_row(row: object) -> bool:
    """Twin of ``isPromptMessage``: a ``user`` row the person typed.

    Not a sub-agent completion persisted under ``user`` in older scrollback, not
    a steer they took back, and not a row the gateway wrote to drive a workflow.
    """
    if not isinstance(row, dict) or row.get("role") != "user":
        return False
    meta = row.get("meta")
    if isinstance(meta, dict):
        if meta.get("steerState") == "retracted":
            return False
        if meta.get(KAS_MARKER_META_KEY) is True and meta.get("human") is not True:
            return False
    return not is_subagent_completion_row(row.get("content"), meta)


def newest_prompt_in(rows: list[dict], first_index: int, *, budget: int) -> Found | None:
    """The newest prompt among *rows*, reading at most *budget* of them from the end.

    *first_index* is the corpus index of ``rows[0]``.
    """
    stop = max(0, len(rows) - max(0, budget))
    for i in range(len(rows) - 1, stop - 1, -1):
        if is_prompt_row(rows[i]):
            return first_index + i, rows[i]
    return None


def newest_durable_prompt_before(
    conv_log: ConversationLog, key: str, before: int, *, budget: int
) -> Found | None:
    """The newest prompt among *key*'s durable rows ``[0, before)``. BLOCKING.

    Reads one page of ``_SCAN_PAGE_ROWS`` at a time, newest first, and stops at
    the first prompt or after *budget* rows.
    """
    end = before
    stop = max(0, before - max(0, budget))
    while end > stop:
        page = conv_log.read_messages_chained_page(
            key, limit=min(_SCAN_PAGE_ROWS, end - stop), before=end
        )
        rows = page.messages
        if not rows:
            return None
        start = end - len(rows)
        found = newest_prompt_in(rows, start, budget=len(rows))
        if found is not None:
            return found
        end = start
    return None


def _may_be_prompt(raw: bytes) -> bool:
    """Whether the line *raw* can hold a ``user`` row, told without parsing it.

    Most lines have the shape every writer here leaves, with another role at their beginning.
    In a line of another shape the role is looked for: a text holds its quotes escaped, so it
    does not hold these bytes, and a JSON writer may spell a letter as an escape (``\\u0075``).
    """
    if other_role(raw.rstrip(b"\r\n"), _PROMPT_ROLES):
        return False
    if b'"user"' in raw:
        return True
    return b"\\u00" in raw and (b"\\u006" in raw or b"\\u007" in raw)


def _kept_strides(conv_log: ConversationLog, key: str, file: IndexedFile) -> _StrideFinds | None:
    """What is known of the strides of *file*, None when nothing can be kept of it."""
    if file.mark is None or not file.stride_rows:
        return None
    kept = conv_log._prompt_strides.get(key)
    chain, rows = file.mark.chain, file.stride_rows
    if kept is None or (kept.chain, kept.stride_rows) != (chain, rows):
        kept = conv_log._prompt_strides[key] = _StrideFinds(chain, rows, {})
    return kept


def _newest_in_stride(
    file: IndexedFile, stride: int, end: int, kept: _StrideFinds | None
) -> Found | None:
    """The newest prompt among the rows of *stride* before row *end* of *file*."""
    rows = file.rows(stride)
    if kept is not None and len(rows) < kept.stride_rows:
        kept = None  # the last stride, which more rows may join
    moved = 0 if file.mark is None else file.mark.moved
    if kept is not None and rows.start in kept.newest:
        place = kept.newest[rows.start]
        if place is None:
            return None
        if place[0] < end:
            row = file.record(Line(place[0], place[1] + moved, place[2] + moved))
            if row is None or not is_prompt_row(row):
                raise FileMoved("another row stands in the place of a prompt")
            return place[0], row
    newest: Line | None = None
    found: Found | None = None
    for line in reversed(file.lines(stride, _may_be_prompt)):
        if newest is not None and line.row >= end:
            continue
        row = file.record(line)
        if row is None or not is_prompt_row(row):
            continue
        newest = newest or line
        if line.row < end:
            found = line.row, row
            break
    if kept is not None:
        kept.newest[rows.start] = newest and (newest.row, newest.start - moved, newest.end - moved)
    return found


def _newest_in_file(
    conv_log: ConversationLog, key: str, file: IndexedFile, before: int, stop: int
) -> Found | None:
    """The newest prompt among the rows ``[stop, before)`` of *file*, *key*'s own."""
    kept = _kept_strides(conv_log, key, file)
    end = before
    while end > stop:
        stride = file.stride_of(end - 1)
        found = _newest_in_stride(file, stride, end, kept)
        if found is not None:
            return found if found[0] >= stop else None
        end = file.rows(stride).start
    return None


def _newest_indexed_prompt_before(
    conv_log: ConversationLog, key: str, before: int, *, budget: int
) -> Found | None:
    """:func:`newest_durable_prompt_before` by the row index of the chat's files. BLOCKING.

    Raises :class:`FileMoved` when a file does not stay what its index says, or ends below
    *before*: the scan page by page has an answer for that.
    """
    stop = max(0, before - max(0, budget))
    _keys, indexed = conv_log._read_projection._indexed_chain(key)
    base = sum(index.row_count for _name, index in indexed)
    if before > base:
        raise FileMoved("the chat holds fewer rows than the page was read from")
    for name, index in reversed(indexed):
        end = base
        base -= index.row_count
        if base >= before or not index.row_count:
            continue
        if end <= stop:
            break
        with history_indexed_file.opened(conv_log, name, index) as file:
            found = _newest_in_file(
                conv_log, name, file, min(before, end) - base, max(0, stop - base)
            )
        if found is not None:
            return base + found[0], found[1]
    return None


def scan_durable(conv_log: ConversationLog, key: str, before: int, *, budget: int) -> Found | None:
    """:func:`newest_durable_prompt_before`, where any read failure means None. BLOCKING.

    The scan reads rows the page itself does not, after the page was read, so a
    row the reader cannot decode there, or a rewrite that lands meanwhile, must
    cost the banner its fallback, never the page.
    """
    try:
        try:
            return _newest_indexed_prompt_before(conv_log, key, before, budget=budget)
        except FileMoved:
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
    :func:`finish_scan`, which the page's read runs in its own worker-thread hop
    (``slot_page_read``).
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
