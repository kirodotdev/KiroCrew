"""Keep the display on while Computer Use drives the desktop.

A display that sleeps mid-run takes the apps the agent is driving out of reach,
and most of the agent's actions (accessibility presses, value sets, background
posts) are not user input, so they do not reset the idle timer. When the owner
turns on ``keep_screen_awake`` in the keystone, each authorized Computer Use call
takes a lease for its session, and a :class:`power.SleepInhibitor` with
``keep_display_on`` is held while any lease is live.

A lease ends three ways, so a hold never outlives its run:

* ``computer_end_turn`` releases the calling session's lease at once;
* a run that stops calling (it finished, failed, or its turn was cancelled) lets
  its lease expire :data:`LEASE_SECS` after its last call;
* the gateway dying ends the helper by construction (``caffeinate -w`` and the
  Linux pid watch follow the gateway pid; Windows clears the request with the
  process), and an in-place restart calls :func:`stop_shared` first.

One thread owns the inhibitor, because the Windows request is thread-scoped and
the tool calls arrive on pool threads.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Protocol

from kiro_crew.computer_use.types import TurnFence

logger = logging.getLogger(__name__)

#: How long after a session's last Computer Use call the display stays held. Long
#: enough to span the pause between two calls of one run, and short enough that a
#: run that stops without ``computer_end_turn`` gives the screen back within minutes.
LEASE_SECS = 300.0

#: How often the owning thread re-checks the hold while it is engaged, so a
#: helper that died mid-run is respawned (``SleepInhibitor`` does the respawn).
VERIFY_SECS = 15.0

REASON = "Kiro Crew is driving the desktop"


class _Inhibitor(Protocol):
    def set_active(self, active: bool) -> None: ...


def _default_inhibitor() -> _Inhibitor:
    from kiro_crew.power import SleepInhibitor

    return SleepInhibitor(REASON, keep_display_on=True)


class DisplayAwakeHold:
    """Per-session leases on one display-awake hold. Thread-safe."""

    def __init__(
        self,
        inhibitor_factory: Callable[[], _Inhibitor] = _default_inhibitor,
        *,
        lease_secs: float = LEASE_SECS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._inhibitor_factory = inhibitor_factory
        self._lease_secs = lease_secs
        self._clock = clock
        self._cond = threading.Condition()
        self._deadlines: dict[str, float] = {}
        self._fence = TurnFence()
        self._changed = False
        self._stopped = False
        self._thread: threading.Thread | None = None

    def hold(self, session_key: str, *, turn: int | None = None) -> None:
        """Start or extend *session_key*'s lease. A no-op once stopped, or once a turn later
        than *turn* held or released it."""
        with self._cond:
            if self._stopped or self._fence.late(session_key, turn):
                return
            self._deadlines[session_key] = self._clock() + self._lease_secs
            self._changed = True
            if self._thread is None:
                thread = threading.Thread(
                    target=self._run, name="computer-use-display-awake", daemon=True
                )
                try:
                    thread.start()
                except RuntimeError:
                    # Keeping the screen on is best-effort: the call it serves runs anyway.
                    logger.debug("computer-use display-awake thread did not start", exc_info=True)
                    return
                self._thread = thread
            self._cond.notify_all()

    def release(self, session_key: str, *, turn: int | None = None) -> None:
        """End *session_key*'s lease now, unless a turn later than *turn* held or released it."""
        with self._cond:
            if self._fence.late(session_key, turn):
                return
            if self._deadlines.pop(session_key, None) is not None:
                self._changed = True
                self._cond.notify_all()

    def stop(self, timeout: float = 5.0) -> None:
        """Release every lease, refuse new ones and wait for the release to land."""
        with self._cond:
            self._stopped = True
            self._deadlines.clear()
            self._changed = True
            self._cond.notify_all()
            thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def _live_locked(self) -> bool:
        now = self._clock()
        for key in [k for k, deadline in self._deadlines.items() if deadline <= now]:
            del self._deadlines[key]
        return bool(self._deadlines)

    def _wait_secs_locked(self) -> float:
        if not self._deadlines:
            return 0.0
        next_expiry = min(self._deadlines.values()) - self._clock()
        return max(0.0, min(next_expiry, VERIFY_SECS))

    def _run(self) -> None:
        inhibitor: _Inhibitor | None = None
        try:
            inhibitor = self._inhibitor_factory()
            while True:
                with self._cond:
                    live = self._live_locked()
                    self._changed = False
                    stopped = self._stopped
                inhibitor.set_active(live)
                if stopped:
                    return
                with self._cond:
                    if live:
                        self._cond.wait_for(lambda: self._changed, self._wait_secs_locked())
                    else:
                        self._cond.wait_for(lambda: self._changed)
        except Exception:
            logger.debug("computer-use display-awake hold failed", exc_info=True)
        finally:
            try:
                if inhibitor is not None:
                    inhibitor.set_active(False)
            except Exception:
                logger.debug("computer-use display-awake release failed", exc_info=True)
            with self._cond:
                self._thread = None


_shared: DisplayAwakeHold | None = None  # process-cache-ok: one hold per gateway
_shared_lock = threading.Lock()


def get_shared() -> DisplayAwakeHold:
    """The gateway's one hold, built on first use."""
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = DisplayAwakeHold()
        return _shared


def stop_shared() -> None:
    """Release the gateway's hold and refuse every later lease. Safe to repeat.

    Builds the hold first when none exists yet, so a call still in flight when
    the gateway stops cannot start a helper afterwards through a fresh hold.
    """
    get_shared().stop()


def register_shared(hold: DisplayAwakeHold | None) -> None:
    """Install *hold* as the shared one (``None`` forgets it); the test seam."""
    global _shared
    with _shared_lock:
        _shared = hold


__all__ = [
    "LEASE_SECS",
    "REASON",
    "VERIFY_SECS",
    "DisplayAwakeHold",
    "get_shared",
    "register_shared",
    "stop_shared",
]
