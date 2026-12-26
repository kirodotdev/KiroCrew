"""What a decision model's last failure means for the next decision, for every provider.

A refused key, no key or a used-up quota fails every decision of a model alike. So after one,
none is sent for :data:`HOLD_SECS`, or until the owner changes the model, the consent or a key
(:func:`clear`). Any other failure, a late answer too, means nothing for the next decision.

The gate opens an :class:`Attempt` for each decision it sends on the endpoint lane, and tells
it how the attempt ended. :func:`reason` is what the Decisions card shows. It outlasts the
hold: it stays until an answer comes, or :func:`clear`. Everything is kept in memory, by the
configured address and model.

Attempts overlap, so each one speaks only for what it saw. An answer takes away only the
failure that was there when its attempt began, and a decision that read its config before the
last :func:`clear` changes nothing: it used the old key or setting.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable

KEY_REFUSED = "key_refused"
QUOTA_USED = "quota_used"
NO_KEY = "no_key"

HOLD_SECS = 600.0

_BY_STATUS = {401: KEY_REFUSED, 403: KEY_REFUSED, 402: QUOTA_USED}


@dataclass(frozen=True, eq=False)
class _Failure:
    why: str
    #: On :func:`_clock`; ``0.0`` holds nothing.
    until: float


_lock = threading.Lock()
_failures: "dict[str, _Failure]" = {}
_generation = 0
_on_change: "Callable[[], None]" = lambda: None


def _clock() -> float:
    return time.monotonic()


def on_change(listener: "Callable[[], None]") -> None:
    """Call *listener*, the newest one only, each time a shown reason comes, changes or goes."""
    global _on_change
    _on_change = listener


def held(model: str) -> bool:
    """Whether no decision is sent to *model* now."""
    with _lock:
        last = _failures.get(model)
        return last is not None and last.until > _clock()


def reason(model: str) -> str:
    """Why *model* last failed, or ``""``."""
    with _lock:
        last = _failures.get(model)
        return last.why if last is not None else ""


def clear() -> None:
    """The owner changed the model, the consent or a key: ask again."""
    global _generation
    with _lock:
        _generation += 1
        shown = bool(_failures)
        _failures.clear()
    if shown:
        _on_change()


def generation() -> int:
    """Changes with each :func:`clear`."""
    with _lock:
        return _generation


class Attempt:
    """One decision on its way to *model*."""

    def __init__(self, model: str, generation: int) -> None:
        """*generation*: :func:`generation` from before the decision read its config."""
        self._model, self._generation = model, generation
        with _lock:
            self._saw = _failures.get(model)

    def answered(self) -> None:
        """A usable answer came."""
        with _lock:
            if self._generation != _generation or self._saw is None:
                return
            if _failures.get(self._model) is not self._saw:
                return
            del _failures[self._model]
        _on_change()

    def failed(self, exc: BaseException) -> None:
        why, holds = _read(exc)
        if not why:
            return
        with _lock:
            last = _failures.get(self._model)
            if self._generation != _generation:
                return
            if not holds and last is not None and last.until > _clock():
                return
            _failures[self._model] = _Failure(why, _clock() + HOLD_SECS if holds else 0.0)
        if last is None or last.why != why:
            _on_change()


def _read(exc: BaseException) -> "tuple[str, bool]":
    """The reason in a provider's own exception, by what it carries and never by whose it is,
    and whether it holds the next decisions."""
    from kiro_crew.platform.interfaces import DecisionRefused

    if isinstance(exc, DecisionRefused):
        # It sent nothing, and nobody tells core of a sign-in, so it is asked again.
        return (NO_KEY if exc.reason == "signed-out" else ""), False
    said = getattr(exc, "failure", None)
    if said in (KEY_REFUSED, QUOTA_USED, NO_KEY):
        return str(said), True
    status = getattr(exc, "status", None)
    return (_BY_STATUS.get(status, "") if isinstance(status, int) else ""), True


__all__ = [
    "Attempt",
    "KEY_REFUSED",
    "NO_KEY",
    "QUOTA_USED",
    "clear",
    "generation",
    "held",
    "on_change",
    "reason",
]
