"""The sliced slot-list pass: Runtime Fabric behaviour behind ``slots_push``'s seams.

Loaded only with the Runtime Fabric switch on. With it off every slot-list pass
runs inline in ``slots_push._do_slots_broadcast``, exactly as on main.

A pass over a long list builds its bare rows on a task, :data:`SLOT_PASS_SLICE_S`
at a time, letting a waiting person's turn take the loop between slices; then every
frame is still sent in one step by ``slots_push.broadcast(state, rows, ...)``. The frames a
slot-patch or a sub-agent patch re-states while a pass runs are noted here, so the
pass builds those rows again (:func:`note_restated`, :func:`note_subagent_rows`).
The window after a pass is stretched by the pass's own time
(:func:`pass_interval`). A chat-list comparison a patch asks for waits out such a window
too, and the next broadcast makes it where one comes first (:func:`compare_later`).

Instance fields of ``DashboardState`` this module reads and writes:
``_slots_last_pass_secs``, ``_slots_pass_owed``, ``_slots_pass_patched``,
``_slots_pass_subagents``, ``_slots_pass_superseded``, ``_slots_pass_task``.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import weakref
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kiro_crew.cpu_lane import person_frame_wait
from kiro_crew.dashboard import state as _slots_push
from kiro_crew.dashboard.slot_projection import turn_in_flight
from kiro_crew.dashboard.state import (
    _SLOTS_BROADCAST_BYTES_PER_S,
    _SLOTS_BROADCAST_INTERVAL_S,
    _SLOTS_BROADCAST_MAX_INTERVAL_S,
    SLOT_PASS_SLICE_S,
    _build_rows,
    _finish_rows,
)

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger("kiro_crew.dashboard.state")


#: A shorter list (about one slice of rows) runs inline: a slow first pass never slices it.
_SLICED_PASS_MIN_ROWS = 100

#: Loop turns a sliced pass round yields before its first gate check: a send's turn takes
#: two task hops (``turn_dispatch.spawn_guarded_turn``'s wrapper, then the turn) to its gate.
_DISPATCH_HOPS = 2


def run_slots_pass(self: DashboardState) -> None:
    """One broadcast: inline while the last pass fit in one slice, else sliced on a task.

    Sliced, the push returns before any row is built (:func:`_sliced_slots_pass`). One
    pass runs at a time: one due meanwhile is owed and the running pass makes it. Off
    the serving loop, or on a loop refusing a task (closing), it runs inline. Called only
    with the Runtime Fabric on (``slots_push.push_slots_update``'s seam).
    """
    from kiro_crew.dashboard import start_waits_push_fabric

    start_waits_push_fabric.slots_listed(self)
    loop = self._serving_loop
    if (
        loop is None
        or loop is not self._running_loop()
        or getattr(self, "_slots_last_pass_secs", 0.0) < SLOT_PASS_SLICE_S
        or len(self._slots) < _SLICED_PASS_MIN_ROWS
    ):
        self._do_slots_broadcast()
        return
    if self._slots_pass_task is not None:
        self._slots_pass_owed = True
        return
    sliced = _sliced_slots_pass(self)
    try:
        self._slots_pass_task = loop.create_task(sliced)
    except RuntimeError:
        sliced.close()
        self._do_slots_broadcast()


async def _sliced_slots_pass(self: DashboardState) -> None:
    """Build the bare rows in slices, then send every frame in one step, as the inline pass does."""
    try:
        while True:
            # A send pushes before it dispatches its turn: the turn's two task hops (the
            # wrapper, then the turn) reach the gate before this round checks it.
            for _ in range(_DISPATCH_HOPS):
                await asyncio.sleep(0)
            await person_frame_wait(step=False)  # a waiting person first; this round has its pushes
            self._slots_pass_owed = self._slots_pass_superseded = False
            self._slots_pass_patched, self._slots_pass_subagents = set(), {}
            try:
                if (
                    self._slots_push_legacy_owed
                    and not self._slots_push_all_owed
                    and not self._has_legacy_slots_audience()
                ):
                    self._do_slots_broadcast()  # takes the flags, reaches nobody, builds nothing
                else:
                    rows, busy = await _sliced_rows(self)
                    if self._slots_push_suspend:  # its exit sends the list, once it is whole
                        self._slots_push_pending = True
                        return
                    if self._slots_pass_superseded:  # an inline pass sent newer rows: build again
                        self._slots_pass_owed = True
                    else:
                        _slots_push.broadcast(self, rows, busy)
            except Exception:  # its push has returned: logged, as a trailing flush's is
                logger.error("Sliced slots broadcast failed", exc_info=True)
            if not self._slots_pass_owed:
                return
    finally:
        self._slots_pass_task = None
        self._slots_pass_patched = self._slots_pass_subagents = None


async def _sliced_rows(self: DashboardState) -> tuple[list[dict], float]:
    """``serialize_slots()``'s rows, built :data:`SLOT_PASS_SLICE_S` at a time; and the busy seconds.

    Sent, the list is the slots registered then, in their order: a row is built again
    when its slot was created, replaced, re-stated or its turn flipped meanwhile, every row when the
    display redaction moved. Parents, stamps and work summaries follow the last slice.
    """
    from kiro_crew.dashboard.chat_utils_display import display_redaction_stamp  # noqa: PLC0415

    out: list[dict] = []
    saved: dict[str, str] = {}
    busy, started = 0.0, _slots_push._pass_clock()
    flags = {"include_check_status": False, "dashboard_user": False}
    first, before = dict(self._slots), display_redaction_stamp()
    for _ in _build_rows(self, list(first.values()), out, saved, **flags):
        if _slots_push._pass_clock() - started >= SLOT_PASS_SLICE_S:
            busy += _slots_push._pass_clock() - started
            await person_frame_wait()  # and at most 2 s a round, while a person's turn has no frame
            started = _slots_push._pass_clock()
    patched = self._slots_pass_patched or set()
    whole = display_redaction_stamp() != before
    rows_of = {row["key"]: row for row in out}
    # A turn that started or ended since its row was built re-states that row: an
    # idle row sent after a turn started would finalize the live reply.
    again = [
        s
        for key, s in self._slots.items()
        if whole
        or key in patched
        or key not in rows_of
        or first.get(key) is not s
        or rows_of[key].get("running") != turn_in_flight(s)
    ]
    fresh: list[dict] = []
    for _ in _build_rows(self, again, fresh, saved, **flags):
        pass
    for key, counts in (self._slots_pass_subagents or {}).items():
        if key in rows_of:  # a sub-agent patch moved only these two fields
            rows_of[key].update(counts)
    rows_of.update((row["key"], row) for row in fresh)
    out = [rows_of[key] for key in self._slots if key in rows_of]
    rows = _finish_rows(self, out, saved, **flags)
    return rows, busy + _slots_push._pass_clock() - started


#: Set by :func:`push_inline` for the one ``push_slots_update`` call it makes.
_INLINE: contextvars.ContextVar[bool] = contextvars.ContextVar("slots_push_inline", default=False)


def push_inline(state: DashboardState) -> None:
    """``state.push_slots_update()`` for a caller that reads the pass's failure: a
    leading edge's pass stays inline, so it raises there instead of being sliced."""
    token = _INLINE.set(True)
    try:
        state.push_slots_update()
    finally:
        _INLINE.reset(token)


def inline_requested() -> bool:
    """Whether the running ``push_slots_update`` came from :func:`push_inline`."""
    return _INLINE.get()


def note_inline_pass(self: DashboardState, bare: list[dict] | None) -> None:
    """An inline pass is sending rows: a sliced pass in flight never sends older ones."""
    if bare is None and self._slots_pass_task is not None:
        self._slots_pass_superseded = True


def note_restated(self: DashboardState, keys: Iterable[str]) -> None:
    """Rows a frame re-stated while a sliced pass runs: the pass builds them again."""
    patched = self._slots_pass_patched
    if patched is not None:
        patched.update(keys)


def note_subagent_rows(self: DashboardState, rows: list[dict[str, Any]]) -> None:
    """A sub-agent patch's counts, copied onto a running sliced pass's rows; the patch itself
    also counts those waiting in the agent budget's line, as that pass does at its end."""
    from kiro_crew.dashboard import start_waits_push_fabric

    if self._slots_pass_subagents is not None:
        self._slots_pass_subagents.update(
            (row["key"], {k: v for k, v in row.items() if k != "key"}) for row in rows
        )
    start_waits_push_fabric.put_on_rows(self, rows)


# The most of the gateway loop one slot-list pass may take, averaged over its window.
# A pass rebuilds every row on the loop (about 250 ms at 1,000 rows and 800 ms at
# 4,000 on a test host), so past the byte ceiling a fleet's list took a
# quarter to two fifths of the loop and a conductor's own ledger calls timed out
# (1000 workers). The window after a pass is at least the pass over this
# share; a list of a person's own chats passes in milliseconds and keeps the floor.
_SLOTS_BROADCAST_LOOP_SHARE: float = 0.1


def slots_broadcast_interval_for(frame_bytes: int, pass_secs: float = 0.0) -> float:
    """Coalescing window that keeps one socket's slot-list bytes near the budget, and
    the pass that built the list to ``_SLOTS_BROADCAST_LOOP_SHARE`` of the loop."""
    stretched = frame_bytes / _SLOTS_BROADCAST_BYTES_PER_S
    by_bytes = min(_SLOTS_BROADCAST_MAX_INTERVAL_S, max(_SLOTS_BROADCAST_INTERVAL_S, stretched))
    return max(by_bytes, max(0.0, pass_secs) / _SLOTS_BROADCAST_LOOP_SHARE)


def pass_interval(
    self: DashboardState, frame_len: int, pass_started: float, bare_secs: float
) -> float:
    """Record how long this pass held the loop; the window that follows it. The broadcast
    that asks compares the chat list next, so no comparison is owed any more."""
    if (owed := _COMPARES.get(self)) is not None:
        owed.asked, owed.broadcasts = False, owed.broadcasts + 1
    self._slots_last_pass_secs = _slots_push._pass_clock() - pass_started + bare_secs
    return slots_broadcast_interval_for(frame_len, self._slots_last_pass_secs)


@dataclass
class _Compare:
    """The chat-list comparison one state owes for edits no broadcast has compared."""

    asked: bool = False
    #: Broadcasts so far: one during a pass of ours compared newer rows than it built.
    broadcasts: int = 0
    task: asyncio.Task[None] | None = None


_COMPARES: weakref.WeakKeyDictionary[Any, _Compare] = weakref.WeakKeyDictionary()


def compare_later(self: DashboardState, compare: Callable[[Any, list[dict]], None]) -> bool:
    """Take over a comparison an edit asked for (``crew_api_chat_list_events.observe_soon``).

    A worker's title, parent and close each ask for one, and each rebuilds every row on
    the loop: at 700 chats that was a quarter of it. So over a long list it waits one
    window (:func:`slots_broadcast_interval_for`), a broadcast meanwhile makes it, and else
    ``compare(self, rows)`` gets the rows of one sliced pass. ``False``: the list is
    short, and the caller compares on the next loop step.
    """
    if len(self._slots) < _SLICED_PASS_MIN_ROWS:
        return False
    owed = _COMPARES.setdefault(self, _Compare())
    owed.asked = True
    if owed.task is None or owed.task.done():
        owed.task = asyncio.get_running_loop().create_task(_compare_owed(self, owed, compare))
    return True


async def _compare_owed(
    self: DashboardState, owed: _Compare, compare: Callable[[Any, list[dict]], None]
) -> None:
    while owed.asked:
        await asyncio.sleep(slots_broadcast_interval_for(0, self._slots_last_pass_secs))
        if not owed.asked:
            return
        if self._slots_pass_task is not None:  # its broadcast compares; one that fails does not
            continue
        owed.asked, broadcasts = False, owed.broadcasts  # an edit from here on asks again
        restated = self._slots_pass_patched = set()
        try:
            rows, _busy = await _sliced_rows(self)
        except Exception as exc:  # noqa: BLE001 - a list event never fails its caller
            logger.warning("Crew API chat list not read: %s", type(exc).__name__)
            continue
        finally:
            if self._slots_pass_patched is restated:
                self._slots_pass_patched = None
        if owed.broadcasts != broadcasts:
            continue  # it compared newer rows
        if self._slots_pass_task is None:
            compare(self, rows)
        else:  # that pass took the notes of what was re-stated: these rows may be old
            owed.asked = True
