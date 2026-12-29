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

import json
import logging
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.system_notices import is_subagent_completion_row

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog

logger = logging.getLogger(__name__)

#: Rows above the page the scan reads before it gives up (the banner then waits
#: for older pages, as it did before).
PROMPT_ABOVE_SCAN_ROWS = 10_000
#: Rows per durable page read while scanning older rows.
_SCAN_PAGE_ROWS = 250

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
