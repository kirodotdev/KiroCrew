"""Read an aiohttp body to its end, up to a byte cap.

``StreamReader.read(n)`` resolves as soon as ANY bytes are buffered, so a single
``await stream.read(cap + 1)`` returns the first chunk of a body sent in several
writes (a chunked request, a response larger than one TLS record), and a caller
that parses it works on a truncated body. :func:`read_capped` drains the stream
to end of body instead, a chunk at a time, and stops as soon as the running
total passes the cap, so an oversized body is refused mid-stream rather than
buffered whole.

The same function reads a server's request body (``request.content``) and a
client's response body (``response.content``): both are a ``StreamReader``.
"""

from __future__ import annotations

import aiohttp

#: One chunk of a drain: large enough that a typical body arrives in a few
#: iterations, small enough that the over-cap check fires long before an
#: oversized body is held whole.
READ_CHUNK_BYTES = 64 * 1024


async def read_capped(stream: aiohttp.StreamReader, cap: int) -> bytes:
    """The body on *stream* to its end, or its first ``cap + 1`` bytes when longer.

    A result longer than *cap* means "over the cap"; a body of exactly *cap*
    bytes comes back whole.
    """
    chunks: list[bytes] = []
    total = 0
    async for chunk in stream.iter_chunked(READ_CHUNK_BYTES):
        chunks.append(chunk)
        total += len(chunk)
        if total > cap:
            break
    return b"".join(chunks)[: cap + 1]
