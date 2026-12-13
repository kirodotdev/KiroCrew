"""Bounded, process-local connection cooling for automatic model selection.

This is availability evidence, never model-quality evidence or a permission grant.
A host/session restart clears it; unknown paid-task outcomes are not retried here.
"""
from __future__ import annotations

import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Sequence


@dataclass
class _ConnectionState:
    failures: int = 0
    last_failure: float = 0.0
    until: float = 0.0
    last_counted_request: str = ""


# Only a Crew-authorized specialist tool call sets this. A request ID is an
# ephemeral accounting boundary, never a permission token or persisted value.
specialist_request_scope: ContextVar[str] = ContextVar("byo_specialist_request", default="")


class ConnectionHealth:
    def __init__(self, *, durable: bool = False) -> None:
        self._durable = durable
        self._lock = threading.Lock()
        self._states: dict[tuple[str, str], _ConnectionState] = {}

    @staticmethod
    def _key(provider: Any) -> tuple[str, str]:
        from ..paths import app_home
        from .connection_health_store import _fingerprint
        # Share the durable connection scope; the resolved app home is task-local.
        return (str(app_home().resolve()), _fingerprint(provider))

    def remaining(self, provider: Any, *, now: float | None = None,
                  lock_timeout: float | None = None) -> float:
        if self._durable and now is None:
            try:
                from .connection_health_store import remaining as stored_remaining
                return (stored_remaining(provider) if lock_timeout is None
                        else stored_remaining(provider, lock_timeout=lock_timeout))
            except (OSError, ValueError, TypeError, TimeoutError):
                pass  # Availability observations never block the selected model.
        now = time.monotonic() if now is None else now
        with self._lock:
            state = self._states.get(self._key(provider))
            return max(0.0, state.until - now) if state else 0.0

    def remaining_many(self, providers: Sequence[Any], *, now: float | None = None,
                       lock_timeout: float = 15.0) -> tuple[float, ...]:
        """Read a single coherent observation for one routing pass, not a cache."""
        if not providers:
            return ()
        if self._durable and now is None:
            try:
                from .connection_health_store import remaining_many
                return remaining_many(providers, lock_timeout=lock_timeout)
            except (OSError, ValueError, TypeError, TimeoutError):
                pass  # Same advisory fallback as remaining().
        from ..paths import app_home
        from .connection_health_store import _fingerprint
        home = str(app_home().resolve())
        keys = [(home, _fingerprint(provider)) for provider in providers]
        now = time.monotonic() if now is None else now
        with self._lock:
            return tuple(max(0.0, self._states[key].until - now) if key in self._states else 0.0
                         for key in keys)

    def failure(self, provider: Any, exc: BaseException, *, now: float | None = None,
                request_id: str = "") -> float:
        """Cool only repeat transient upstream failures, never refusals or tool decisions."""
        category = str(getattr(exc, "category", "") or "")
        if (category not in {"transport", "timeout", "rate_limit", "overloaded"}
                or not getattr(exc, "retryable", False)
                or getattr(exc, "failover_allowed", True) is False):
            return 0.0
        if self._durable and now is None:
            try:
                from .connection_health_store import failure as stored_failure
                return stored_failure(provider, request_id=request_id)
            except (OSError, ValueError, TypeError, TimeoutError):
                pass
        now = time.monotonic() if now is None else now
        with self._lock:
            key = self._key(provider)
            state = self._states.setdefault(key, _ConnectionState())
            if request_id and state.last_counted_request == request_id:
                return max(0.0, state.until - now)
            state.last_counted_request = request_id
            state.failures = state.failures + 1 if now - state.last_failure <= 120.0 else 1
            state.last_failure = now
            if state.failures >= 2:
                delay = min(120.0, 30.0 * (2 ** min(state.failures - 2, 2)))
                state.until = max(state.until, now + delay)
            # No unlimited catalogue of vanished connections.
            if len(self._states) > 256:
                for old_key, old_state in list(self._states.items()):
                    if old_key != key and old_state.until <= now and now - old_state.last_failure > 120:
                        del self._states[old_key]
                # Also bound a burst of newly observed connections. Availability
                # is advisory; evict the oldest observation, not a permission.
                while len(self._states) > 256:
                    oldest = min((k for k in self._states if k != key),
                                 key=lambda k: self._states[k].last_failure)
                    del self._states[oldest]
            return max(0.0, state.until - now)

    def success(self, provider: Any) -> None:
        if self._durable:
            try:
                from .connection_health_store import success as stored_success
                stored_success(provider)
            except (OSError, ValueError, TypeError, TimeoutError):
                pass
        with self._lock:
            self._states.pop(self._key(provider), None)

    def clear(self) -> None:
        """For controlled tests and process-level reset; not a user trust setting."""
        if self._durable:
            try:
                from .connection_health_store import clear as stored_clear
                stored_clear()
            except (OSError, ValueError, TypeError, TimeoutError):
                pass
        with self._lock:
            self._states.clear()


connection_health = ConnectionHealth(durable=True)


# A private session still needs retry fencing during its turn. Its transient
# health observations neither read nor modify the shared cooldown ledger.
specialist_health_scope: ContextVar[ConnectionHealth | None] = ContextVar(
    "byo_specialist_health", default=None,
)


def connection_health_for(session: Any) -> ConnectionHealth:
    from ..host.crew_session_options import options_for

    if options_for(session).allows_runtime_evidence:
        return connection_health
    return session.private_connection_health
