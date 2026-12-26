"""Read a WeCom server's queue as the host's events shim does: ``events/poll``."""

from __future__ import annotations

from typing import Any

import anyio

from kirocrew_channel_kit.events import ChannelEvents, _SubParams

#: How often :func:`poll` asks again while it waits for an event.
_RETRY_S = 0.05


async def poll(mcp: Any, ctx: Any, cursor: str, wait_s: float = 0.0) -> dict[str, Any]:
    """One ``message.received`` page after *cursor* (which acks up to it), asked again
    until one event is there or *wait_s* passed."""
    # Pinned SDK: the server keeps its extensions in the order it was given them.
    events = next(e for e in mcp._extensions if isinstance(e, ChannelEvents))
    params = _SubParams(name="message.received", cursor=cursor)
    with anyio.move_on_after(wait_s):
        while True:
            page = await events._poll(ctx, params)
            if page["events"] or wait_s <= 0:
                return page
            params = _SubParams(name="message.received", cursor=page["cursor"])
            await anyio.sleep(_RETRY_S)
    return await events._poll(ctx, params)
