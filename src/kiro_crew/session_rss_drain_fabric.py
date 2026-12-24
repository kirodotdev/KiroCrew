"""How a shared engine over its RSS ceiling empties, with the runtime fabric on.

An engine gives its memory back when its process exits, and that takes every chat off
it. A chat reset by the RSS tick keeps its conversation and its next message restores it
on another engine, because the engine it left takes no start any more. So the tick:

* closes the engine to joins at the first reading over the ceiling, whether or not that
  reading is judged (:func:`note_reading`);
* judges the second reading in a row over it although a co-tenant's turn just ended
  (:func:`settled_quiet`): a turn's memory is gone in half a minute, and an engine in use
  all the time would never be read quiet;
* moves every chat that is not working in one pass, not one a tick (:func:`idle_first`,
  :func:`moves_on`). The last one's reset ends the engine;
* looks again every minute until the engine is gone (:func:`drain_pass`), so a chat that
  was mid-turn leaves at the first look between two turns.

Every guard of the tick still decides each chat: a running turn, a sub-agent, an
injection or a held launch keeps it, and the footprint and rebound holds
(``session_rss_rebound``) leave a workload that is large by design alone.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from kiro_crew.metrics.chat_runtime_share import record_reclaimed
from kiro_crew.runtime_ownership import table

if TYPE_CHECKING:
    from kiro_crew.session_cleanup import SessionCleanup, SessionEntry

    Victim = tuple[str, int, int, int, SessionEntry, int]

#: How long one pass goes on moving chats. The cleanup loop's other sweeps wait for it, and
#: a close the engine never answers takes 30 s; the next look moves the rest.
DRAIN_PASS_SECS = 120.0


def note_reading(cleanup: SessionCleanup, pid: int, rss: int, limit: int) -> None:
    """Record one reading of engine *pid*; over *limit*, it takes no new chat from here on."""
    over = cleanup.state.rss_over
    if rss <= limit:
        over.pop(pid, None)
        return
    over.setdefault(pid, cleanup._deps.monotonic())
    if table().close_to_joins(pid):
        record_reclaimed("rss")


def settled_quiet(cleanup: SessionCleanup, pid: int, rss: int, quiet: float, now: float) -> float:
    """The quiet time ``reading_settling`` judges this reading by, once it is recorded.

    Endless for a shared engine an earlier tick read over its ceiling too. A chat alone on
    its engine keeps its own quiet time: two turns a minute apart are two readings of turn
    memory, and it has no co-tenant whose use could keep it from ever being judged.
    """
    from kiro_crew.session_cleanup_spare import rss_limit_for

    rss_limit_for(cleanup, pid, rss)
    since = cleanup.state.rss_over.get(pid, now)
    return math.inf if since < now and table().leases_on_pid(pid) > 1 else quiet


def _working(cleanup: SessionCleanup, key: str) -> bool:
    """Whether *key*'s chat has a background job or workflow running (the idle holds)."""
    try:
        return key in cleanup._deps.idle_held_keys()
    except Exception:
        cleanup._deps.logger.debug("RSS drain: idle holds unreadable", exc_info=True)
        return True


def idle_first(cleanup: SessionCleanup, victims: list[Victim]) -> list[Victim]:
    """*victims* with the working chats last, so none loses a job while an idle one can go."""
    return sorted(victims, key=lambda victim: _working(cleanup, victim[0]))


def moves_on(cleanup: SessionCleanup, key: str, pid: int, began: float) -> bool:
    """Whether the pass that *began* then, and moved a chat off *pid*, moves *key* too."""
    return (
        pid in cleanup.state.rss_over
        and cleanup._deps.monotonic() - began < DRAIN_PASS_SECS
        and not _working(cleanup, key)
    )


async def drain_pass(cleanup: SessionCleanup) -> None:
    """One more RSS tick between two cleanup ticks, while an engine is being emptied.

    An engine whose footprint is not taken yet, or is held, waits for the ordinary tick.
    """
    state = cleanup.state
    live = {pid for _key, pid, _session in cleanup.session_runtime_pids()}
    state.rss_over = {pid: at for pid, at in state.rss_over.items() if pid in live}
    footprints = (state.rss_footprints.get(pid) for pid in state.rss_over)
    if not any(f is not None and f.settled and not f.held_mb for f in footprints):
        return
    try:
        await cleanup._rss_threshold_check()
    except Exception:
        cleanup._deps.logger.exception("RSS drain pass failed")
