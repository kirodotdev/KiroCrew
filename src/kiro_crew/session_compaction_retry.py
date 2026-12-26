"""The threshold compaction a cooldown put off, run when the cooldown ends.

``check_context_usage`` runs at a turn's end and nowhere else, so a compaction that
failed, or one the cooldown declined, would otherwise wait for a person's next message:
a chat past its threshold then starts that turn uncompacted. :class:`CooldownRetry`
asks the gate once more when the cooldown runs out, if the chat is quiet by then. A
chat in a turn is left alone, because that turn's own end asks.

One retry per cause: a failed compaction arms one, a turn end declined by the cooldown
arms one, and a retry that itself fails arms none. So a harness that cannot compact is
asked at most twice per turn, however long the chat then sits idle.
"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.session_compaction import CompactionCoordinator


class CooldownRetry:
    """One pending retry per session key, held by the compaction coordinator."""

    def __init__(self, coordinator: CompactionCoordinator) -> None:
        self._coordinator = coordinator
        self._pending: dict[str, asyncio.TimerHandle] = {}
        #: Keys whose compaction in flight IS a retry, so its failure arms no other.
        self._running: set[str] = set()

    def pending(self, key: str) -> bool:
        """Whether a retry is waiting for *key*'s cooldown to end."""
        return key in self._pending

    def arm_after_failure(self, key: str, session: Any) -> None:
        """A threshold compaction of *session* failed; retry unless it was the retry."""
        if key not in self._running:
            self._arm(key, session)

    def after_turn(self, key: str, session: Any, decline: str | None) -> None:
        """A turn end asked the gate: its answer replaces whatever was pending."""
        self.cancel(key)
        if decline == "cooldown" and session is not None:
            self._arm(key, session)

    def cancel(self, key: str) -> None:
        handle = self._pending.pop(key, None)
        if handle is not None:
            handle.cancel()

    def _arm(self, key: str, session: Any) -> None:
        self.cancel(key)
        # Only the failure cooldown: the long hold after a KAS timeout
        # (``timeout_backoff``) also answers ``cooldown`` and is meant to hold.
        left = self._coordinator.state.cooldown_until.get(key, 0.0) - time.monotonic()
        if left <= 0:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # a reading taken off the loop has nothing to run a retry on
        self._pending[key] = loop.call_later(left, self._fire, key, session)

    def _fire(self, key: str, session: Any) -> None:
        """Ask the gate again for the session the retry was armed on, if it is quiet."""
        self._pending.pop(key, None)
        co = self._coordinator
        owner = co._owner
        if owner.admission_closed:
            return  # stopping: a prompt sent now would miss the drain of running turns
        if owner._sessions.get(key) is not session or session.semaphore.locked():
            return
        provider = session.provider
        pct = provider.context_usage_pct()
        reason = f"context at {pct:.0f}%, retry after cooldown"
        if owner._trigger_compaction(key, reason, pct, provider) == "cooldown":
            # The loop's clock may run a callback a tick before the cooldown ends.
            self._arm(key, session)
            return
        task = co.state.compaction_tasks.get(key)
        if task is not None:
            self._running.add(key)
            task.add_done_callback(lambda _done: self._running.discard(key))
