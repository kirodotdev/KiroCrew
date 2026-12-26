"""Whether a skill-detection pass is running in this process, and who is told.

``GET /api/skills/-/pending`` reports it as ``drafting``, and the gateway's observer turns
a change into a ``skills.drafting_changed`` WebSocket frame.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_RUNNING: set[object] = set()
_CHANGE: list[object] = [None]  # a new token each time a wait starts or ends
_HOOK: Callable[[bool], None] | None = None


def set_skill_drafting_hook(fn: Callable[[bool], None] | None) -> None:
    """Register (or clear, with ``None``) the one observer; a later call replaces it."""
    global _HOOK
    _HOOK = fn


def drafting_state() -> tuple[bool, object]:
    """Whether any pass runs now, and a token that differs once any has started or ended since."""
    with _LOCK:
        return bool(_RUNNING), _CHANGE[0]


def _change(update: Callable[[object], None], wait: object) -> None:
    with _LOCK:
        before = bool(_RUNNING)
        update(wait)
        now, _CHANGE[0] = bool(_RUNNING), object()
    if before == now or (hook := _HOOK) is None:
        return
    try:
        hook(now)
    except Exception:
        # Best-effort: a failing observer never fails the pass it reports.
        logger.debug("skill-drafting observer failed", exc_info=True)


@contextmanager
def skill_drafting() -> Iterator[None]:
    """Mark a pass's wait. Waits overlap; only the first start and last end announce."""
    wait = object()
    _change(_RUNNING.add, wait)
    try:
        yield
    finally:
        _change(_RUNNING.discard, wait)
