"""Process-local paid-intent ownership; not a billing ledger or remote idempotency.

The root Session lock serializes claims with turn replacement and cancellation.
Child task generation is checked under its own lock (root -> task lock order).
No I/O is performed while either lock is held. A claim is never refunded on
unknown dispatch outcome; durable recovery remains responsible for review.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

MAX_PAID_INTENTS_PER_TURN = 64


@dataclass(frozen=True, eq=False, repr=False)
class PaidTurn:
    owner: Any
    turn_id: str
    _intents: set[str] = field(default_factory=set)

    def _current_locked(self) -> bool:
        root = self.owner
        return (root.paid_turn is self and root.active_turn_id == self.turn_id
                and not root.cancel_event.is_set() and not root.steer_event.is_set()
                and not root.retired and not root.replacing)

    def _claim_locked(self, signature: str) -> bool:
        if signature in self._intents or len(self._intents) >= MAX_PAID_INTENTS_PER_TURN:
            return False
        self._intents.add(signature)
        return True

    def current(self) -> bool:
        with self.owner.state_lock:
            return self._current_locked()

    def claim(self, signature: str) -> bool:
        with self.owner.state_lock:
            return self._current_locked() and self._claim_locked(signature)

    def snapshot(self) -> frozenset[str]:
        with self.owner.state_lock:
            return frozenset(self._intents)


@dataclass(frozen=True, repr=False)
class ChildPaidTurn:
    turn: PaidTurn
    task: Any
    generation: int

    @property
    def turn_id(self) -> str:
        return self.turn.turn_id

    def _current_locked(self) -> bool:
        return (self.turn._current_locked() and self.task.generation == self.generation
                and self.task.status == "running" and not self.task.cancel_event.is_set())

    def current(self) -> bool:
        with self.turn.owner.state_lock, self.task.lock:
            return self._current_locked()

    def claim(self, signature: str) -> bool:
        with self.turn.owner.state_lock, self.task.lock:
            return self._current_locked() and self.turn._claim_locked(signature)

    def snapshot(self) -> frozenset[str]:
        return self.turn.snapshot()


def child_paid_turn(parent: Any, task: Any) -> ChildPaidTurn | None:
    scope = getattr(parent, "paid_turn", None)
    if not isinstance(scope, PaidTurn):
        return None
    with scope.owner.state_lock, task.lock:
        if not scope._current_locked() or task.status != "running" or task.cancel_event.is_set():
            return None
        return ChildPaidTurn(scope, task, task.generation)


def paid_turn_current(session: Any, scope: PaidTurn | ChildPaidTurn | None) -> bool:
    return (getattr(session, "paid_turn", None) is scope
            and isinstance(scope, (PaidTurn, ChildPaidTurn))
            and scope.turn_id == getattr(session, "active_turn_id", "") and scope.current())
