"""Answer a KAS engine's hooks question that no turn is there to read.

Fabric-only: with the runtime fabric on, a background engine is told hooks are on, for the
return gate (``runtime_spawn_launch._with_return_gate``). It then asks its client for the
hooks of every tool call and of every background command that ends, and waits for each
answer with no limit of its own. The turn loop answers for the session whose turn it reads
(``session_handle_kas._answer_kas_hooks_request``). A session between turns has no such
reader, nor has one the engine opened itself (a workflow's step, its own sub-agent), so the
command's end was never reported and the step never went on.

Those are answered here, by the runtime's reader, and always empty: the turn loop fires
Crew's hooks itself. The return gate holds a running turn only, so nothing is held here.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

from kiro_crew.acp import kas_wire
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_HOOKS_LIST

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime
    from kiro_crew.acp.types import JsonRpcMessage

logger = logging.getLogger("kiro_crew.acp.runtime")

#: Each question's empty answer. ``executeHook`` is not among them: nothing is listed, so
#: nothing can be executed.
_EMPTY: dict[str, dict[str, list[Any]]] = {
    kas_wire.METHOD_HOOKS_LIST: {"hooks": []},
    kas_wire.METHOD_HOOKS_SESSION_START: {"results": []},
}


def _asks(msg: JsonRpcMessage | None) -> bool:
    """Whether *msg* is a hooks question that waits for an answer."""
    return (
        msg is not None
        and msg.id is not None
        and isinstance(msg.method, str)
        and msg.method in _EMPTY
    )


async def answered(runtime: AcpRuntime, session_id: str, msg: JsonRpcMessage) -> bool:
    """Whether *msg*, just read, is a hooks question no turn will read; it is answered then."""
    if not _asks(msg) or runtime.acp_backend not in ACP_BACKENDS_HOOKS_LIST:
        return False
    if session_id in runtime._session_queues:
        if session_id in runtime._turn_active_sessions:
            return False
        # As every frame of its own keeps a session off the idle sweep.
        runtime._session_activity_at[session_id] = time.monotonic()
    if await runtime._wait_for_answer_capacity(msg, request_kind="hooks list"):
        _answer(runtime, msg)
    return True


def answer_left(runtime: AcpRuntime, session_id: str) -> None:
    """Answer the hooks questions *session_id*'s turn, just ended, left in its queue.

    One that came after the turn loop's last read: the next turn's drain would discard it.
    """
    queue = runtime._session_queues.get(session_id)
    waiting = getattr(queue, "_queue", None)
    if queue is None or not waiting:
        return
    for index in range(len(waiting) - 1, -1, -1):
        if _asks(msg := waiting[index]):
            del waiting[index]
            # The frame leaves unread: it is not owed a task_done().
            queue._unfinished_tasks -= 1  # type: ignore[attr-defined]
            _answer(runtime, msg)


def _answer(runtime: AcpRuntime, msg: JsonRpcMessage) -> None:
    task = asyncio.ensure_future(_send(runtime, msg))
    runtime._answer_tasks.add(task)
    task.add_done_callback(runtime._answer_tasks.discard)


async def _send(runtime: AcpRuntime, msg: JsonRpcMessage) -> None:
    try:
        await runtime.send_response(msg.id, dict(_EMPTY[str(msg.method)]))
    except Exception as exc:  # noqa: BLE001 -- an engine that is gone needs no answer
        logger.debug("a hooks question got no answer: %s", type(exc).__name__)


__all__ = ["answer_left", "answered"]
