"""A ``session/load`` its caller gave up, on an engine other chats keep alive (fabric-only).

The engine finishes a load whose start was stopped or timed out, and then owns the session:
it ignores the chat's next load of it, and a prompt from any other engine is refused. So
such a load is kept to its end and the session it left is closed with its record kept. Until
then the chat's next start goes back to that engine
(``FabricRuntimeOwnership.note_unconfirmed_close``), and its load there waits for the close.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from typing import TYPE_CHECKING, Any, cast

from kiro_crew import cron_wake_fabric
from kiro_crew.acp.session_handle_runtime_contract import AcpRequestTimeout, answer_lost
from kiro_crew.acp.session_provider_shared import close_after_unconfirmed_close
from kiro_crew.acp.types import ACP_BACKENDS_SESSION_EVICTION
from kiro_crew.runtime_ownership import table

if TYPE_CHECKING:
    from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership

logger = logging.getLogger("kiro_crew.acp.runtime")

#: Given-up loads until the session one left is closed, and the closes of
#: :func:`close_beside`, by engine (its ``id``: the task holds the engine) and session id.
_CLOSING: dict[tuple[int, str], asyncio.Task[None]] = {}


async def wait_closed(runtime: Any, session_id: str) -> None:
    """Wait until no load of *session_id* that was given up, and no close of it, is left on
    *runtime*."""
    closing = _CLOSING.get((id(runtime), session_id))
    if closing is not None:
        with cron_wake_fabric.waiting():  # another start's load: no run time
            await asyncio.wait({closing})


async def load_or_close(
    runtime: Any, session_id: str, session_key: str | None, request: Coroutine[Any, Any, Any]
) -> Any:
    """The answer of *request*, the load of *session_id*; given up, it is closed later.

    On a host that closes no session the load is awaited as main awaits it.
    """
    if runtime.acp_backend not in ACP_BACKENDS_SESSION_EVICTION:
        return await request
    load = asyncio.ensure_future(request)
    try:
        return await asyncio.shield(load)
    except BaseException:
        closing = asyncio.create_task(
            _close_once_settled(runtime, session_id, session_key or "", load)
        )
        _CLOSING[(id(runtime), session_id)] = closing
        given_up = runtime.__dict__.setdefault("_given_up_loads", set())
        given_up.add(session_id)

        def settled(_closing: asyncio.Task[None]) -> None:
            _CLOSING.pop((id(runtime), session_id), None)
            given_up.discard(session_id)

        closing.add_done_callback(settled)
        pid = getattr(runtime, "pid", None)
        if isinstance(pid, int):
            owners = cast("FabricRuntimeOwnership", table())
            owners.note_unconfirmed_close(pid, session_key or "", session_id)
        raise


async def _close_once_settled(
    runtime: Any, session_id: str, session_key: str, load: asyncio.Future[Any]
) -> None:
    await asyncio.wait({load})
    failure = None if load.cancelled() else load.exception()
    unanswered = isinstance(failure, AcpRequestTimeout) or answer_lost(failure)
    if load.cancelled() or not (failure is None or unanswered):
        return  # refused: it restored nothing
    await close_left(runtime, session_id, session_key)


async def close_left(runtime: Any, session_id: str, session_key: str) -> None:
    """Close the session a failed load left on *runtime*, with its record kept (``session/close``).

    Left resident, the engine keeps owning the session and refuses a prompt from any other
    engine ("loaded in another program") for as long as other chats keep it alive, and takes
    no new array for that id. A close that is not confirmed sends *session_key*'s next start
    back to this engine. A host that closes no session is asked as main asks it.
    """
    if runtime.acp_backend not in ACP_BACKENDS_SESSION_EVICTION:
        await runtime.evict_session(session_id)
        return
    gone = False
    try:
        gone = await runtime.evict_session(session_id) is not False
    except Exception:  # noqa: BLE001 - recorded below as not confirmed
        logger.debug("closing an abandoned load failed", exc_info=True)
    finally:
        if not gone:
            close_after_unconfirmed_close(runtime, session_key, session_id)


def close_beside(runtime: Any, session_id: str, session_key: str) -> asyncio.Task[None]:
    """:func:`close_left` beside the caller, one at a time: a turn that asks for it ends at
    once, and a Stop of that turn cannot cut it short. A later load there waits for it."""
    place = (id(runtime), session_id)
    closing = _CLOSING.get(place)
    if closing is None:
        closing = asyncio.create_task(close_left(runtime, session_id, session_key))
        _CLOSING[place] = closing
        closing.add_done_callback(lambda _closing: _CLOSING.pop(place, None))
    return closing
