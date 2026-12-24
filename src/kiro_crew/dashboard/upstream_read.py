"""Reading an upstream HTTP response up to a byte cap.

It lives outside :mod:`kiro_crew.dashboard.handlers` because the source-provider owners
read through it and that package's init loads every one of them: an owner that imported
the package would start that load while it is itself half built, and an owner reading
it at import would fail. Other callers reach :func:`read_capped_response` through
:mod:`kiro_crew.dashboard.handlers._shared`, which serves this same function.
"""

from __future__ import annotations

import aiohttp

from kiro_crew.stream_capped_read import read_capped


async def read_capped_response(resp: "aiohttp.ClientResponse", cap: int) -> bytes:
    """Read *resp*'s body to EOF, returning at most ``cap + 1`` bytes.

    A single ``StreamReader.read(n)`` resolves as soon as ANY bytes are
    buffered, so the caller would work on a truncated body; this drains the
    body through :func:`kiro_crew.stream_capped_read.read_capped`, which stops
    as soon as the running total passes *cap*. ``len(body) > cap`` means the
    body exceeded the cap; a body of exactly *cap* bytes is delivered complete.
    """
    return await read_capped(resp.content, cap)
