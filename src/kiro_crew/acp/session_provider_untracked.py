"""A turn the session's handle does not track while the engine still runs it.

A prior ``cancel()`` (``_cancelled``) or a synthetic terminal (the cancel-unacked
recovery, a tool stall, the turn ceiling, an abandoned consumer) leaves the handle
reading no active turn, so ``cancel`` answers ``no_turn``. The engine was never
told, or never answered, and keeps running the prompt. What still says so is the
runtime: the prompt's routed id stays until the engine answers it
(``AcpRuntime.session_prompt_unanswered``). A Stop that finds ``no_turn`` asks
:func:`cancel_untracked_turn` to send that session its ``session/cancel`` and wait
the same budget for the answer, so ``stop_turn`` ends a turn that keeps running
instead of reporting it idle.

Each function here is an ``AcpSessionProvider`` method: the class binds it by name,
so it reads the provider's own state on the instance, and a patch of the method on
the class or on an instance reaches every caller.

Instance fields read: ``_handle``, ``_runtime``. Handle field written:
``_stale_probe`` (cleared as a real cancel clears it).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

from kiro_crew.acp.session_handle import AcpRuntimeDead
from kiro_crew.agent_sdk.capabilities import capabilities_for

if TYPE_CHECKING:
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.providers.base import CancelOutcome

#: The provider's logger: an untracked turn is part of that session's story.
logger = logging.getLogger("kiro_crew.acp.session_provider")

#: How often a Stop re-reads whether the engine answered the prompt it cancelled.
_POLL_SECS = 0.25


def native_turn_running(self: AcpSessionProvider) -> bool:
    """Whether the engine on a live runtime still owes this session's prompt an answer.

    Read as exactly ``True`` from both probes, so a runtime that cannot answer
    (a double, a stand-in) reads not running and never triggers the cancel below.
    A Kiro Cloud turn (``turn_survives_disconnect``) never counts: it runs off this
    process, so a local reset would not end it.
    """
    return (
        self.turn_survives_disconnect is not True
        and self._runtime.is_alive() is True
        and self._runtime.session_prompt_unanswered(self._handle.session_id) is True
    )


async def cancel_untracked_turn(
    self: AcpSessionProvider, *, wait_ack_timeout: float = 0.0
) -> CancelOutcome:
    """Cancel a turn the handle does not track, then wait for the engine's answer.

    ``no_turn`` when the engine owes no answer: the session is idle. Otherwise the
    session's ``session/cancel`` goes out and the engine has *wait_ack_timeout*
    seconds to answer the prompt: ``acked`` when it does, ``timeout`` when it is
    still running, so the caller can end the backend. ``error`` when the cancel
    cannot be sent.
    """
    if not self.native_turn_running():
        return "no_turn"
    logger.warning(
        "session %s: no tracked turn, but the engine still owes its prompt an answer; "
        "sending session/cancel",
        self._handle.session_id,
    )
    if not capabilities_for(self.backend).keeps_history_on_cancel:
        self.essential_delivery.invalidate()
    try:
        if self._handle.has_unfinished_turn:
            # The handle already cancelled this turn and its loop still runs, so it
            # keeps its own grace: re-sending would push its unacked terminal later.
            # This Stop is the user's, though, so the ending belongs to it, not to a
            # pending watchdog probe (a real cancel clears the same flag).
            self._handle._stale_probe = False
        else:
            await self._handle.cancel(grace_secs=wait_ack_timeout)
    except AcpRuntimeDead:
        return "error"
    except Exception:
        logger.warning("AcpSessionProvider.cancel_untracked_turn failed", exc_info=True)
        return "error"
    # ponytail: a bounded poll of the routed-id table, at most the Stop budget
    # (a zero budget answers "timeout": sent, not confirmed). An "answered" event
    # set by the reader would replace it if this path gets hot.
    deadline = time.monotonic() + wait_ack_timeout
    while self.native_turn_running():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return "timeout"
        await asyncio.sleep(min(_POLL_SECS, remaining))
    # A runtime that died during the wait answered nothing.
    return "acked" if self._runtime.is_alive() is True else "error"
