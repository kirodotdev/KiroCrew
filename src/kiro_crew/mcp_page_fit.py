"""Fit a page of listed rows under the tool-reply cut.

``build_tool_response`` sanitizes every reply and keeps only its first
``MAX_RESPONSE_LEN`` characters, so a page of long rows loses its tail: torn JSON
without the ``has_more`` and ``next_offset`` the caller pages on with. This leaves
rows out instead, measured on the text as the sanitizer leaves it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

# From the owners, not the ``kiro_crew.validation`` facade: ``kirocrew-mate`` loads this
# at start, and the facade would load every validation owner with it.
from kiro_crew.validation_parts.input_bounds import MAX_RESPONSE_LEN
from kiro_crew.validation_parts.text_sanitizer import sanitize_string


def fit_page_reply(
    page: dict[str, Any],
    offset: int,
    render: Callable[[dict[str, Any]], str],
    budget: int | None = None,
) -> str:
    """Render *page* (``entries``, ``has_more``, ``next_offset``), leaving rows out past the cut.

    A page whose rendering fits is returned exactly as rendered. Otherwise it keeps
    the most leading rows that fit (at least one) with ``has_more`` true and
    ``next_offset`` at *offset* plus the rows kept, so the next page starts at the
    first row left out. Binary search: each trial renders the whole page, which
    redaction may change, so the size is read after it. A smaller *budget* (a caller
    whose engine cuts a tool result shorter) stands in for both the cut and the
    trimmed size.
    """
    ceiling = MAX_RESPONSE_LEN if budget is None else min(budget, MAX_RESPONSE_LEN)
    text = render(page)
    rows = page.get("entries")
    if not isinstance(rows, list) or len(sanitize_string(text)) <= ceiling:
        return text

    # Read only here: that module loads the facade, which the start of a call avoids.
    from kiro_crew.mcp_session_read_fit import MAX_READ_REPLY_CHARS

    limit = MAX_READ_REPLY_CHARS if budget is None else min(budget, MAX_READ_REPLY_CHARS)

    def kept(count: int) -> str:
        if count == len(rows):
            # Every row stays: the page's own pagination fields are still true.
            return render(page)
        return render(
            {**page, "entries": rows[:count], "has_more": True, "next_offset": offset + count}
        )

    lo, hi = 1, len(rows)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if len(sanitize_string(kept(mid))) <= limit:
            lo = mid
        else:
            hi = mid - 1
    return kept(lo)
