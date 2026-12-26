"""Fit a ``session_read_message`` reply under the tool-reply cut.

``build_tool_response`` sanitizes every reply and keeps only its first
``MAX_RESPONSE_LEN`` characters, so an oversized read loses its newest rows and
the closing cursor line the caller pages on with. This leaves rows out instead,
measured on the text as the sanitizer leaves it.
"""

from __future__ import annotations

from collections.abc import Callable

# From the owners, not the ``kiro_crew.validation`` facade: the facade loads every
# owner (cron schemas, croniter, pytz, dateutil), about 2.7 MB in mcp-dashboard.
from kiro_crew.validation_parts.input_bounds import MAX_RESPONSE_LEN
from kiro_crew.validation_parts.text_sanitizer import sanitize_string

#: What a trimmed reply is cut down to, short of the cut so the reply keeps room
#: for anything the tool layer adds after it. A caller on KAS, whose cut is
#: smaller, gets a smaller ``read_budget`` from the read route.
MAX_READ_REPLY_CHARS = MAX_RESPONSE_LEN - 10_000

#: What ends a row cut short to fit, as the local read marks a capped row.
_CUT_MARK = " …[truncated]"


def fit_read_reply(
    head: str,
    rows: list[str],
    indexes: list[int | None],
    cursor_line: Callable[[int | None], str],
    *,
    since_read: bool,
    budget: object = None,
) -> str:
    """Join *head*, *rows* and the cursor line, leaving rows out past the cut.

    ``cursor_line(None)`` is the reply's own cursor line; ``cursor_line(n)`` points
    a ``since`` read at row *n*. A reply that fits is returned exactly as joined.
    Otherwise a tail read leaves out its oldest rows, keeping its cursor, and a
    ``since`` read its newest, resuming at the first row left out. One row always
    stays, cut short when it passes the cut by itself.

    *budget* is the read route's ``read_budget``, named for a caller whose engine
    cuts a tool result shorter. A positive whole number under
    ``MAX_READ_REPLY_CHARS`` stands in for both figures: a reply longer than it
    leaves rows out the same way until it is under it. Anything else is ignored.
    """
    ceiling, limit = MAX_RESPONSE_LEN, MAX_READ_REPLY_CHARS
    if isinstance(budget, int) and not isinstance(budget, bool) and 0 < budget < limit:
        ceiling = limit = budget
    text = "\n".join([head, *rows, cursor_line(None)])
    if len(sanitize_string(text)) <= ceiling:
        return text
    # Each line is measured between newlines: sanitizing joins nothing across a
    # newline, so the sanitized reply is the sum of its sanitized lines.
    resumable = since_read and all(isinstance(index, int) for index in indexes)
    if since_read and not resumable:
        # shortcut: with no row positions a since read cannot resume past what it
        # leaves out, so it stays whole; the local read always sends them.
        return text
    sizes = [_sent_len(row) + 1 for row in rows]
    lo, hi = 0, len(rows)
    used = _sent_len(head) + sum(sizes)
    while hi - lo > 1:
        resume = indexes[hi - 1] if resumable else None
        cursor = cursor_line(resume + 1 if resume is not None else None)
        if used + 1 + _sent_len(cursor) <= limit:
            break
        if resumable:
            hi -= 1
            used -= sizes[hi]
        else:
            used -= sizes[lo]
            lo += 1
    last = indexes[hi - 1] if resumable else None
    cursor = cursor_line(last + 1 if last is not None else None)
    kept = rows[lo:hi]
    room = limit - _sent_len(head) - _sent_len(cursor) - 2
    if _sent_len(kept[0]) > room:
        # The one row left passes the cut alone (a crew row has no length cap). It
        # is cut as the sanitizer will send it, so a row sanitizing lengthens fits too.
        sent = sanitize_string(f".{kept[0]}.")[1:-1]
        kept = [sent[: max(room - len(_CUT_MARK), 0)] + _CUT_MARK]
    return "\n".join([head, *kept, cursor])


def _sent_len(line: str) -> int:
    """How long *line* is once sanitized as one line of a longer reply.

    The sentinels keep the edge trim, which runs once on the whole reply, off it.
    """
    return len(sanitize_string(f".{line}.")) - 2
