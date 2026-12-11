"""The ``[MCP SERVERS]`` block of a prompt, brought up to date when the prompt is written.

A turn's context is built first and its prompt is written later: the turn's
gates, its hooks and its picture encoding run in between. The block says which
of the session's MCP servers are still starting, and a server that connects in
that time would still be named: the model would spend a ``mcp_server_wait``
call on a server it can already use.

So the block is read again here, by both transports, right after the prompt's
blocks are built and before they are written. The session's report holds the
block as its prompt carries it and the call that builds it again
(``McpSessionReport.turn_block``, handed over by
``context_assembly.mcp_servers``). The block built from the states as they are
then takes the old one's place in the prompt, or nothing does when every server
it named has connected.

Only the prompt that carries the block is changed. One without it (a command, a
side question, a prompt built before a newer block) goes out as it is.

True when the block is read here, not when the prompt leaves and not when the
model reads it. The read is the last awaited step of building the request: the
request is encoded and waits for the runtime's write lock after it, and the
model produces its reply later still. A server that connects in that time is
still named as starting; the block's instruction has the model wait before it
says anything, and that wait then answers at once.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)


async def refresh(session: Any, blocks: list[dict[str, Any]]) -> None:
    """Replace the ``[MCP SERVERS]`` block in *blocks* with the one true of *session* now.

    *session* is the transport's own session object (an ``AcpSessionHandle`` or
    an ``AcpClient``); its MCP report is read from it. *blocks* are the
    prompt's content blocks, changed in place. Nothing is changed when the
    report holds no block or when no text block carries the one it holds. Never
    raises: a block that cannot be built again is sent as built.
    """
    report = getattr(session, "_mcp_report", None)
    built, again = getattr(report, "turn_block", ("", None))
    if not built or again is None:
        return
    carriers = [
        block
        for block in blocks
        if block.get("type") == "text" and built in str(block.get("text") or "")
    ]
    if not carriers:
        # Usual for a prompt built without a block. Logged because it is also what
        # a later rewrite of the block's text would look like, and that is silent.
        logger.debug("the session's [MCP SERVERS] block is not in this prompt; sent as built")
        return
    try:
        # Off the loop, as the first build is: it reads the session and may read config.
        fresh = await asyncio.to_thread(again)
    except Exception:  # noqa: BLE001 - a stale block is never worth a failed turn
        logger.debug("[MCP SERVERS] block could not be built again", exc_info=True)
        return
    for block in carriers:
        block["text"] = block["text"].replace(built, fresh)
