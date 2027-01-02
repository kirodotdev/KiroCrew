"""The runtime fabric's start place for a pre-warm (``chat_turn.eager_spawn._eager_spawn``),
loaded only with the switch on. It lives outside ``chat_turn``: that package imports
each of its modules when the runner composes.

With the switch off a pre-warm past main's cap is skipped and one under it takes a
permit of main's ``asyncio.Semaphore`` (``chat_runner._eager_spawn_sem``). With it on a
person's own ``/clear`` respawn also sets ``focus_resume``, beside the focus-driven
resume prefetch, so that start waits here ahead of the queued BACKGROUND pre-warms.

A page that shows a chat nobody has written in starts that chat's session again here
(:func:`start_unused_chat`).
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from kiro_crew.runtime_ownership import table
from kiro_crew.start_priority import PrioritySemaphore, StartPriority

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership

#: The fabric's permits, built at its first use: a start that founds a process waits
#: here at its start priority instead of being skipped. One per process, as main's.
_SEM: PrioritySemaphore | None = None


def place_sem() -> PrioritySemaphore:
    """The fabric's pre-warm permits, ``chat_runner._EAGER_SPAWN_MAX_CONCURRENT`` wide."""
    global _SEM
    if _SEM is None:
        from kiro_crew.dashboard import chat_runner

        _SEM = PrioritySemaphore(chat_runner._EAGER_SPAWN_MAX_CONCURRENT)
    return _SEM


def _harness_of(slot: Any) -> str | None:
    """The harness *slot*'s session starts on: its own pick, else its Bot's or the
    gateway's as the watcher last read it, never a disk read on the loop; None when it
    cannot be told, which rules no engine out."""
    from kiro_crew.config import live
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.worker_mcp_selection import runs_on

    if slot is None:
        return None
    try:
        picked = (
            cast(Any, chat_runner)._slot_backend_allocation_kwargs(slot).get("backend_override")
        )
        if picked is not None:
            return picked
        cfg = live.snapshot()
        return runs_on(cfg, effective_session_key(slot)) if cfg is not None else None
    except Exception:  # noqa: BLE001 - an unknown harness only skips the prediction's check
        return None


@contextlib.asynccontextmanager
async def start_place(
    priority: StartPriority, focus_resume: bool, slot: Any = None, sessions: Any = None
) -> AsyncIterator[Any]:
    """Wait for the place of *slot*'s pre-warm in its own folder and on its own harness.

    Yields :func:`join` when it joins a shared process, else None, and gives back the
    permit it took then.
    """
    from kiro_crew import cpu_lane
    from kiro_crew.dashboard.chat_utils import effective_session_key

    # This task's own class, as its claim will set it, so the prediction reads the same.
    cpu_lane.PRIORITY.set(priority)
    ownership = cast("FabricRuntimeOwnership", table())
    own_chat = slot is not None and ownership.is_person_chat(effective_session_key(slot))
    cpu_lane.PERSON_PLACEMENT.set(focus_resume or own_chat)
    # A focus waits ahead of queued BACKGROUND pre-warms (main skips those at the cap),
    # and gives its permit back at the class it took it at.
    place = StartPriority.FOREGROUND if focus_resume else priority
    folder = getattr(slot, "project", "") or getattr(sessions, "_pool_cwd", "") or ""
    known = {
        "work_dir": str(Path(str(folder))) if folder else None,
        "acp_backend": _harness_of(slot),
    }
    joins_shared = await _start_place(place, **known)
    try:
        yield join if joins_shared else None
    finally:
        if not joins_shared:
            place_sem().release(place)


async def join(sessions: Any, _key: str, allowance: int, *, signal_generation: Any) -> bool:
    """Admit a pre-warm that joins a shared process, called in ``_admit_prefetch``'s place.

    It takes no place of *allowance*, but the critical band's zero still ends every idle
    pre-warm. Always True.
    """
    if allowance <= 0:
        from kiro_crew.dashboard import chat_runner

        # The runner binds the name at run time, over its own registry.
        await cast(Any, chat_runner)._evict_prefetches_beyond(sessions, 0)
    return True


async def _start_place(priority: StartPriority, **known: str | None) -> bool:
    """Wait until this pre-warm may start; True when it joins a shared process. *known* is
    what :meth:`FabricRuntimeOwnership.join_place_free` takes.

    A start that joins a shared process already running or launching takes no
    permit: with a shared runtime there is no start limit. One that would found a
    process waits in :func:`place_sem` at *priority* (FIFO, foreground first)
    rather than being skipped, and goes without a permit the moment a shared place
    opens while it waits. False means it holds a permit at *priority*, which the
    caller releases. A person's message does not wait here: their turn starts the
    session itself, and this start then stands down.
    """
    ownership = cast("FabricRuntimeOwnership", table())
    sem = place_sem()
    if ownership.join_place_free(**known):
        return True
    acquire = asyncio.create_task(sem.acquire(priority))
    try:
        while not acquire.done():
            change = asyncio.create_task(ownership.wait_for_place_change())
            try:
                await asyncio.wait({acquire, change}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                change.cancel()
            if not acquire.done() and ownership.join_place_free(**known):
                acquire.cancel()
                # Gathered, so a cancel of this start itself is never read as the permit's.
                await asyncio.gather(acquire, return_exceptions=True)
                if acquire.cancelled():
                    return True
    except BaseException:
        acquire.cancel()
        if acquire.done() and not acquire.cancelled() and acquire.exception() is None:
            sem.release(priority)
        raise
    acquire.result()
    return False


def is_unused_chat(state: DashboardState, slot: Any, session_key: str) -> bool:
    """Whether *slot* is a chat a person opened and nobody has written in, with no saved
    session to bring back. The one its create started ended with its engine or with the
    gateway, and having run nothing it left none."""
    from kiro_crew.dashboard.ready_worker import is_unused
    from kiro_crew.kas_workflows.launch_setting import resumes_saved_session

    return (
        not slot.window_pending  # it has rows, and reading them would hold the loop
        and not resumes_saved_session(state.sessions, session_key)
        and is_unused(state, slot.key, slot)
        and slot.executor != "remote"  # a relay archive, which never runs here
        and cast("FabricRuntimeOwnership", table()).is_person_chat(session_key)
    )


def _a_start_waits(state: DashboardState) -> bool:
    """Whether any start waits its turn in one of the lines a start can stand in."""
    from kiro_crew.agent_budget import AGENT_BUDGET
    from kiro_crew.agent_sdk.chat_runtime_sharing_fabric import engine_starts_in_line
    from kiro_crew.cold_start_sizing import _UNSHARED

    permits = state.sessions._start_sem
    on_another_harness = _UNSHARED.get(permits)
    return bool(
        AGENT_BUDGET.waits
        or permits.queued
        or (on_another_harness is not None and on_another_harness.queued)
        or engine_starts_in_line()
        or place_sem().queued
    )


def start_unused_chat(state: DashboardState, slot: Any) -> asyncio.Task[None] | None:
    """Start *slot*'s session again, as its create did: a page shows it, so a message is
    about to come, and one sent meanwhile waits for this start.

    None is made while starts are staggered after a crash or while any start waits for its
    place, nor after one of this chat's failed: its first message then makes its own and
    shows its own error. (One that got no answer from Kiro is not counted as failed: the
    next look after its hold makes another.) A start already pending, its create's or
    another window's, is kept and is not the caller's to cancel.
    """
    from kiro_crew.dashboard.cautious_boot import start_is_staggered
    from kiro_crew.dashboard.chat_runner import schedule_eager_spawn

    pending = slot._eager_spawn_task
    if (
        start_is_staggered()
        or slot._eager_spawn_failures
        # This one, FOREGROUND so that a message can join it, would pass that one.
        or _a_start_waits(state)
        or (pending is not None and not pending.done())
    ):
        return None
    return schedule_eager_spawn(state, slot, start_priority=StartPriority.FOREGROUND, debounce=0.0)
