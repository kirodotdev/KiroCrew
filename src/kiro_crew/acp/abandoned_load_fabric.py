"""A ``session/load`` its caller gave up, on an engine other chats keep alive (fabric-only).

The engine finishes a load whose start was stopped or timed out, and then owns the session:
it ignores the chat's next load of it, and a prompt from any other engine is refused. So
such a load is kept to its end and the session it left is closed with its record kept, and
the next load of the same id on that engine waits for the close.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any
from weakref import WeakKeyDictionary

from kiro_crew.acp.session_handle_runtime_contract import AcpRequestTimeout
from kiro_crew.acp.session_provider_shared import close_after_unconfirmed_close

logger = logging.getLogger("kiro_crew.acp.runtime")

#: Each engine's given-up loads by session id, until the session one left is closed.
_CLOSING: WeakKeyDictionary[Any, dict[str, asyncio.Task[None]]] = WeakKeyDictionary()


async def wait_closed(runtime: Any, session_id: str) -> None:
    """Wait until no load of *session_id* that was given up is left on *runtime*."""
    closing = _CLOSING.get(runtime, {}).get(session_id)
    if closing is not None:
        await asyncio.wait({closing})


async def load_or_close(
    runtime: Any, session_id: str, session_key: str | None, request: Coroutine[Any, Any, Any]
) -> Any:
    """The answer of *request*, the load of *session_id*; given up, it is closed later."""
    load = asyncio.ensure_future(request)
    try:
        return await asyncio.shield(load)
    except BaseException:
        closing = asyncio.create_task(
            _close_once_settled(runtime, session_id, session_key or "", load)
        )
        _CLOSING.setdefault(runtime, {})[session_id] = closing
        closing.add_done_callback(lambda _t: _CLOSING.get(runtime, {}).pop(session_id, None))
        raise


async def _close_once_settled(
    runtime: Any, session_id: str, session_key: str, load: asyncio.Future[Any]
) -> None:
    await asyncio.wait({load})
    failure = None if load.cancelled() else load.exception()
    if load.cancelled() or not (failure is None or isinstance(failure, AcpRequestTimeout)):
        return  # refused: it restored nothing
    gone = False
    try:
        gone = await runtime.evict_session(session_id) is not False
    except Exception:  # noqa: BLE001 - recorded below as not confirmed
        logger.debug("closing an abandoned load failed", exc_info=True)
    finally:
        if not gone:
            close_after_unconfirmed_close(runtime, session_key, session_id)
