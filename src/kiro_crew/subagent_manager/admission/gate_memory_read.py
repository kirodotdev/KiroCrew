"""The spawn gate's memory-floor verdict: whether the floor is off for a start, whether
the per-lane memory share holds it, and the host reading it is judged on.

``spawn_impl`` asks ``floor_verdict`` once, after pricing the start. The answer is a
``MemoryReadPoint`` when the reading must be taken off the event loop (the caller takes
it on a worker and re-enters the gate with it), else ``(floor_off, lane_held, mem_ok,
avail_gb, memory_cause)``.

A function here whose first parameter is ``self`` is a ``_GateMixin`` method: the class
binds it under the same name in ``admission/gate.py``. It does not end in ``_impl``, so
it runs on this module's own globals and imports every name it uses inside its body;
the host reader comes off the ``subagent`` facade, so a patch there reaches it.

The manager fields this module uses. Writes: none. Reads: ``_admission``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any

    from .gate import _GateMixin
    from .types import MemoryReadPoint


def floor_verdict(
    self: _GateMixin,
    *,
    min_mem: float,
    floor_gb: float | None,
    queue_params: dict[str, Any],
    execution: Any,
    backend: str | None,
    shared_parent: str | None,
    parent_session_key: str,
    agent_id: str,
    dispatch_now: bool,
    child: bool,
    vetted: bool,
    memory_reading: tuple[float, str] | None,
    stop_before_read: bool,
) -> MemoryReadPoint | tuple[bool, bool, bool, float, str]:
    """The floor's verdict for one start: a ``MemoryReadPoint`` to take the reading off
    the loop, else ``(floor_off, lane_held, mem_ok, avail_gb, memory_cause)``.

    *min_mem* is the bar (the floor plus the startup reserve, or the raw floor when that
    is not positive) and *floor_gb* the floor itself as the gate read it, ``None`` from
    an unreadable config; *shared_parent* is the parent's session key of a start that shares
    its parent's process. *vetted* says the policy gates ran on this pass (the gate's
    ``_gate``). *memory_reading* is the worker's reading on the second half of an
    off-loop read; *stop_before_read* asks for that split instead of reading here.
    """
    from kiro_crew.subagent import (
        MEMORY_CAUSE_READ_UNANSWERED,
        check_memory_available,
        pop_memory_check_cause,
    )

    from .types import MemoryReadPoint

    adm = self._manager._admission
    # A disabled floor (``agent.spawn_min_memory_gb`` <= 0) takes no reading
    # at all, so an unanswered read can never hold back a start it does not
    # gate. ``min_mem`` is still the raw floor here: the reserve is only added
    # to a positive one.
    lifted = min_mem > 0 and adm.floor_lifted_for(execution, backend, shared_parent, floor_gb)
    floor_off = min_mem <= 0 or lifted
    # The per-lane memory share: while another lane waits for
    # memory below its share, a root start of a lane already at or above its
    # own waits too, whatever the host reads, so the memory goes to the
    # starved lane next. No reading is taken for it. A nested start is never
    # held by it: its parent is a running tree of that lane, which frees its
    # memory only once its children have run.
    lane_held = (
        not dispatch_now
        and not floor_off
        and not child
        and adm.lane_share_holds(parent_session_key, agent_id)
    )
    if lane_held:
        return floor_off, lane_held, False, -1.0, self.MEMORY_CAUSE_LANE_SHARE
    if lifted and stop_before_read and not vetted and not dispatch_now:
        # A row ``spawn_async`` committed skips the policy gates on this first
        # pass (``prepare_spawn`` ran them before the commit's awaits) and
        # relies on the read's re-entry to vet it again. A lifted floor still
        # stops it here for that; the reading it brings back is not judged.
        return MemoryReadPoint(min_gb=min_mem, params=dict(queue_params))
    if dispatch_now or floor_off:
        return floor_off, lane_held, True, -1.0, ""
    if memory_reading is not None:
        # The second half of an off-loop read (``MemoryReadPoint``): the
        # reading is the worker's, the fit is decided HERE, on the loop,
        # against the bar recomputed by the gate, so a start admitted while the
        # read ran is charged. -1 is the reader's "unmeasurable": fail open.
        # A worker that never answered read nothing at all: it waits.
        avail_gb, memory_cause = memory_reading
        mem_ok = memory_cause != MEMORY_CAUSE_READ_UNANSWERED and (
            avail_gb < 0 or avail_gb >= min_mem
        )
        return floor_off, lane_held, mem_ok, avail_gb, memory_cause
    if stop_before_read:
        # An event-loop caller: the reader walks cgroup files, so it is taken
        # on a worker and the gate re-entered with it. Nothing is reserved
        # yet, so nothing leaks if the caller never comes back.
        return MemoryReadPoint(min_gb=min_mem, params=dict(queue_params))
    pop_memory_check_cause()  # drop a cause left by any earlier reading
    mem_ok, avail_gb = check_memory_available(min_gb=min_mem)
    return floor_off, lane_held, mem_ok, avail_gb, pop_memory_check_cause()
