"""Shared fail-closed byte limit for optional App plugin ZIP uploads."""
from __future__ import annotations

from typing import Any


async def read_bounded_zip(request: Any, *, limit: int, too_large: str) -> bytes:
    """Bound both advertised and streamed size; leave parsing to plugin owners."""
    if request.content_length is not None and request.content_length > limit:
        raise ValueError(too_large)
    size = 0
    chunks: list[bytes] = []
    async for chunk in request.content.iter_chunked(64 * 1024):
        size += len(chunk)
        if size > limit:
            raise ValueError(too_large)
        chunks.append(chunk)
    return b''.join(chunks)
