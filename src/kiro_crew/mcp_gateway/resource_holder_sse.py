"""The server-sent events reader of the remote resource holder.

:mod:`kiro_crew.mcp_gateway.resource_holder_http` reads every event stream a
remote MCP server answers with (its listen stream and an event-stream POST
answer) through :func:`_sse_events`, which splits lines itself and bounds what
one event may buffer (:data:`MAX_EVENT_BYTES`).
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Optional

#: Largest single SSE event or JSON answer accepted; a bigger event is skipped. A
#: ``resources/updated`` notification is a few hundred bytes.
MAX_EVENT_BYTES = 1024 * 1024

_UTF8_BOM = b"\xef\xbb\xbf"
_LINE_END = re.compile(rb"[\r\n]")


def _sse_event(data: list[bytes]) -> list[dict[str, Any]]:
    """The JSON-RPC messages one event carries: one object, or each object of a batch."""
    try:
        msg = json.loads(b"\n".join(data).decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):  # nested too deep: skipped
        return []
    if isinstance(msg, dict):
        return [msg]
    if isinstance(msg, list):
        return [item for item in msg if isinstance(item, dict)]
    return []


def _is_data(line: bytes | bytearray) -> bool:
    return line.startswith(b"data:")


def _partial_too_long(
    line: bytearray, size: int, oversize: bool, limit: int = MAX_EVENT_BYTES
) -> bool:
    """Whether the unfinished *line* is already past :data:`MAX_EVENT_BYTES`, counted
    as :func:`_sse_events` counts a finished one: a data line's value (its field
    name and leading spaces left out) plus one separator, on top of *size*.

    Leading spaces of a data value are dropped from *line* here (a finished line
    drops them too), so what is buffered stays bounded.
    """
    if not _is_data(line) or oversize:
        return len(line) > limit
    if size + len(line) - 5 + 1 <= limit:
        return False  # cannot be over, whatever its leading spaces
    spaces = 0
    while 5 + spaces < len(line) and line[5 + spaces] == 0x20:
        spaces += 1
    if spaces:
        del line[5 : 5 + spaces]
    return size + len(line) - 5 + 1 > limit


def _is_event_stream(headers: Any) -> bool:
    """Whether a response's media type is ``text/event-stream`` (case-insensitive)."""
    return headers.get("Content-Type", "").split(";", 1)[0].strip().lower() == "text/event-stream"


async def _sse_messages(
    content: Any, on_oversize: Callable[[], None] = lambda: None, *, limit: int = MAX_EVENT_BYTES
) -> Any:
    """Each JSON object an event stream carries, one at a time (see :func:`_sse_events`)."""
    async for event in _sse_events(content, on_oversize, limit=limit):
        for msg in event:
            yield msg


async def _sse_events(
    content: Any,
    on_oversize: Callable[[], None] = lambda: None,
    on_skip: Optional[Callable[[], None]] = None,
    *,
    limit: int = MAX_EVENT_BYTES,
) -> Any:
    """The JSON objects of each event of a stream; oversize and malformed events are skipped.

    *on_skip* is called for each skipped event.

    Lines are split here rather than by aiohttp's line reader, whose own line
    limit would end the stream on a long event instead of skipping it. At most
    :data:`MAX_EVENT_BYTES` (or *limit*) of one event is buffered. *on_oversize* is called once
    for each event skipped as oversize, so its loss is reported.
    """
    pending = bytearray()
    data: list[bytes] = []
    size = 0
    oversize = False
    in_long_line = False
    # Where the unscanned bytes of the partial line start: a long line is never
    # rescanned from its start.
    scan = 0
    skip_lf = False
    first = True
    async for chunk in content.iter_any():
        pending += chunk
        if first and len(pending) >= len(_UTF8_BOM):
            # A stream may open with one UTF-8 byte order mark, which is not data.
            first = False
            if pending.startswith(_UTF8_BOM):
                del pending[: len(_UTF8_BOM)]
                scan = 0
        # The start of the current line. Lines are cut by index and the consumed
        # bytes dropped once per chunk, so no byte is scanned or moved twice.
        pos = 0
        while True:
            # SSE ends a line with CRLF, LF or CR alone: one pass finds the first.
            found = _LINE_END.search(pending, max(pos, scan))
            if found is None:
                del pending[:pos]
                too_long = not in_long_line and _partial_too_long(pending, size, oversize, limit)
                scan = len(pending)  # after the check, which may drop leading spaces
                if too_long:
                    # Inside one overlong line: keep nothing of it, and its rest
                    # up to the terminator is discarded with it. A data line is
                    # counted as a finished one is, so where the chunks split it
                    # never changes whether its event is delivered.
                    if _is_data(pending) and not oversize:
                        on_oversize()
                        oversize, data = True, []
                    in_long_line = True
                    pending.clear()
                    scan = 0
                elif in_long_line:
                    pending.clear()
                    scan = 0
                break
            cut = found.start()
            step = 1
            if cut == pos and skip_lf and pending[cut] == 0x0A:
                # The LF of a CRLF whose CR ended the previous chunk.
                pos += 1
                skip_lf = False
                continue
            skip_lf = False
            if pending[cut] == 0x0D:
                if cut + 1 == len(pending):
                    # A CR last in the chunk ends its line now; a LF that
                    # follows in the next chunk is the rest of a CRLF.
                    skip_lf = True
                elif pending[cut + 1] == 0x0A:
                    step = 2
            line = bytes(pending[pos:cut])
            pos = scan = cut + step
            if in_long_line:
                # The end of the overlong line cleared above, not a blank line: the
                # event it belongs to stays dropped until a real blank line.
                in_long_line = False
                continue
            if not line:
                event = _sse_event(data) if data and not oversize else []
                if event:
                    yield event
                elif (data or oversize) and on_skip is not None:
                    on_skip()  # an event was dropped: its reader may need to say so
                data, size, oversize = [], 0, False
            elif line.startswith(b"data:") and not oversize:
                chunk_data = line[5:].lstrip(b" ")
                # The separator counts too, so empty fields cannot grow the list unbounded.
                size += len(chunk_data) + 1
                if size > limit:
                    on_oversize()
                    oversize, data = True, []
                else:
                    data.append(chunk_data)
