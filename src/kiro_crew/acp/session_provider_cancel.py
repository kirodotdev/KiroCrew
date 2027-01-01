"""A Stop on the session's turn: :func:`cancel`.

A turn that waits at Kiro's per-user request limit gate (``kiro_crew.acp.request_limit_gate``)
has sent nothing yet, so the Stop ends its wait and reports ``acked``. A turn the handle does
not track goes to ``cancel_untracked_turn`` (``session_provider_untracked``). Any other turn
gets the handle's cancel, and with ``wait_ack_timeout`` the Stop waits that long for the turn
to end.

Each function here is an ``AcpSessionProvider`` method: the class binds it by name, so it
reads the provider's own state on the instance, and a patch of the method on the class or on
an instance reaches every caller.

Instance fields read: ``_handle``, ``backend``, ``essential_delivery``.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from kiro_crew.acp import request_limit_gate
from kiro_crew.acp.runtime import AcpRuntimeDead
from kiro_crew.agent_sdk.capabilities import capabilities_for

if TYPE_CHECKING:
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.providers.base import CancelOutcome

#: The provider's logger: a cancel that fails is part of that session's story.
logger = logging.getLogger("kiro_crew.acp.session_provider")


async def cancel(
    self: AcpSessionProvider, *, wait_ack_timeout: float = 0.0, recovery: bool = False
) -> CancelOutcome:
    """Cancel the current turn, or end its wait at the request limit gate."""
    if request_limit_gate.abort_waiting(self._handle):
        return "acked"
    if not self._handle.is_turn_active:
        if recovery:
            return await self.cancel_untracked_turn(
                wait_ack_timeout=wait_ack_timeout, recovery=True
            )
        return await self.cancel_untracked_turn(wait_ack_timeout=wait_ack_timeout)
    if not capabilities_for(self.backend).keeps_history_on_cancel:
        self.essential_delivery.invalidate()
    try:
        await self._handle.cancel(grace_secs=wait_ack_timeout, recovery=recovery)
        if wait_ack_timeout > 0:
            done = await self._handle.wait_turn_done(timeout=wait_ack_timeout)
            # A turn the handle ended itself because the agent never
            # answered the cancel is no ack: the agent may still run it.
            acked = done and not self._handle.cancel_went_unacked
            return "acked" if acked else "timeout"
        return "acked"
    except AcpRuntimeDead:
        return "error"
    except Exception:
        logger.warning("AcpSessionProvider.cancel failed", exc_info=True)
        return "error"
