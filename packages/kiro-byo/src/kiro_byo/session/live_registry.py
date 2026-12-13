"""Process-local ownership of live Session identities, independent of ACP I/O.

The registry does not grant permissions, persist history or cancel a turn.
The adapter still performs those effects using the existing Crew and storage
fences.  Compatibility aliases expose the same containers, not copies.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import TYPE_CHECKING

from ..errors import SessionBusyError

if TYPE_CHECKING:
    from ..session.session_state import Session


class LiveSessionRegistry:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.sessions: dict[str, Session] = {}
        self.restoring: set[str] = set()
        self.retiring: dict[str, Session] = {}
        self.workers: set[threading.Thread] = set()

    def get(self, session_id: str) -> Session | None:
        with self.lock:
            return self.sessions.get(session_id)

    @contextmanager
    def restore_claim(self, session_id: str):
        """Reserve identity without holding the registry lock during disk I/O."""
        with self.lock:
            if session_id in self.restoring or session_id in self.retiring:
                raise SessionBusyError("session restore/retirement already in progress")
            old = self.sessions.get(session_id)
            if old is not None:
                if old.retired or old.replacing or old.active_turn or old.turn_lock.locked():
                    raise SessionBusyError("session has an active turn; restore refused")
                old.replacing = True
            self.restoring.add(session_id)
        try:
            yield
        finally:
            with self.lock:
                self.restoring.discard(session_id)
                if old is not None:
                    old.replacing = False

    @contextmanager
    def publish(self, session: Session, *, restoring: bool = False):
        """Publish atomically; hold a replaced owner's turn lock for cleanup."""
        old = None
        old_locked = False
        with self.lock:
            claimed = session.session_id in self.restoring
            if session.session_id in self.retiring or claimed != restoring:
                raise SessionBusyError("session lifecycle transition in progress")
            old = self.sessions.get(session.session_id)
            if old is not None and old is not session:
                if old.retired or old.active_turn or (old.replacing and not restoring):
                    raise SessionBusyError("session has an active turn; replacement refused")
                old_locked = old.turn_lock.acquire(blocking=False)
                if not old_locked:
                    raise SessionBusyError("session has an active turn; replacement refused")
                old.retired = True
            self.sessions[session.session_id] = session
        try:
            yield old if old is not session else None
        finally:
            if old_locked:
                old.turn_lock.release()

    def retire(self, session_id: str) -> Session | None:
        with self.lock:
            if session_id in self.restoring or session_id in self.retiring:
                raise SessionBusyError("session lifecycle transition in progress")
            old = self.sessions.pop(session_id, None)
            if old is not None:
                old.retired = True
                self.retiring[session_id] = old
            return old

    def finish_retirement(self, session: Session) -> None:
        with self.lock:
            if self.retiring.get(session.session_id) is session:
                self.retiring.pop(session.session_id, None)

    def local_health(self) -> bool:
        """Check registry identity/fencing invariants, not disk or model health."""
        with self.lock:
            if self.sessions.keys() & self.retiring.keys() or self.restoring & self.retiring.keys():
                return False
            return (all(key == session.session_id and not session.retired
                        for key, session in self.sessions.items())
                    and all(key == session.session_id and session.retired
                            for key, session in self.retiring.items())
                    and all(not session.replacing or key in self.restoring
                            for key, session in self.sessions.items()))

    def snapshot(self) -> tuple[Session, ...]:
        with self.lock:
            return tuple(self.sessions.values())

    def drain(self) -> tuple[Session, ...]:
        """Shutdown only after inbound execution has quiesced."""
        with self.lock:
            sessions = tuple(self.sessions.values())
            self.sessions.clear()
            return sessions
