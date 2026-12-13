"""When and how a knowledge pool worker's conversation is dropped.

``LLMPool._maybe_recycle`` (``maybe_recycle`` here) decides after each call, while the
worker is still checked out; ``AcpWorker.reset_conversation`` does it. On kiro-cli the
worker keeps its process and opens an empty session on it
(``AcpClient.new_conversation``), so it is reset after every call and each prompt is
sent alone. Every other backend, and a kiro worker whose reset in place has failed
once, restarts its process at the pool's ``WORKER_RECYCLE_PCT`` / ``WORKER_RECYCLE_CALLS``.

Each function here whose first parameter is ``self`` is a method of the class it
names: the class binds it by name, so it reads and writes the instance's own state.
The pool's names are read through the ``llm_pool`` module at call time, so a patch on
that module reaches this one too.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO
from kiro_crew.knowledge import extraction_backend

if TYPE_CHECKING:
    from kiro_crew.knowledge.llm_pool import AcpWorker, LLMPool, Worker

logger = logging.getLogger("kiro_crew.knowledge.llm_pool")


async def maybe_recycle(self: LLMPool, idx: int, worker: Worker) -> None:
    """Reset *worker*'s conversation once its transcript has grown enough.

    A worker that resets in place keeps its process, so it is reset after every
    call and each prompt is sent alone.

    Runs while the worker is still checked out, so no other caller can send
    into a half-reset session. Every knowledge prompt is self-contained, so a
    reset loses nothing — and it must land BEFORE the backend's own
    auto-compaction, which bills a summarization turn over the whole
    transcript every time it fires.

    A failed reset is not fatal: the worker is left reporting dead and
    ``acquire()`` replaces it on the next checkout.
    """
    from kiro_crew.knowledge import llm_pool as _pool

    worker.calls_since_reset += 1
    try:
        pct = worker.context_pct()
    except Exception:
        pct = 0.0
    by_pct = pct >= _pool.WORKER_RECYCLE_PCT
    in_place = worker.resets_in_place()
    if not (by_pct or in_place) and worker.calls_since_reset < _pool.WORKER_RECYCLE_CALLS:
        return
    if in_place:
        logger.debug("LLMPool: resetting worker %d conversation in place", idx)
    else:
        reason = f"context at {pct:.0f}%" if by_pct else f"{worker.calls_since_reset} calls"
        logger.info("LLMPool: recycling worker %d conversation — %s", idx, reason)
    try:
        await worker.reset_conversation()
    except Exception:
        logger.warning(
            "LLMPool: worker %d conversation reset failed; will be replaced on " "next acquire",
            idx,
            exc_info=True,
        )


def resets_in_place(self: AcpWorker) -> bool:
    # Kiro only (measured 0.65 s against 2.0 s for a restart); others keep the restart.
    client = self._client
    return (
        client is not None
        and not self._in_place_failed
        and getattr(client, "backend", None) == ACP_BACKEND_KIRO
    )


async def reset_conversation(self: AcpWorker) -> None:
    """Start an empty session: in place on kiro (tools re-confirmed), else ``start()``.

    ``start()`` already tears the previous client down and moves the sweep shield to
    the new PID, so re-running it is the whole restart. In place, the new session gets
    what ``start()`` gives a fresh one: the zero-tool check, a pick's model and the
    effort (``new_conversation`` deletes the ended session's transcript).
    """
    client = self._client
    if client is not None and self.resets_in_place():
        try:
            before = await asyncio.to_thread(client.authored_spec_declares_zero_tools)
            await client.new_conversation()
            if await asyncio.to_thread(
                client.effective_spec_declares_zero_tools, authored_before_spawn=before
            ):
                if self._backend_key:
                    await extraction_backend.align_spec_model(client, self._backend_key)
                self._effective_effort = None
                await self._apply_effort()
                self.calls_since_reset = 0
                return
            logger.warning("AcpWorker: zero-tool spec unconfirmed after reset; restarting")
        except Exception:
            logger.warning("AcpWorker: reset in place failed; restarting", exc_info=True)
        self._in_place_failed = True
    await self.start()
    self.calls_since_reset = 0
