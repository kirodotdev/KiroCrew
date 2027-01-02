"""A chat closed while its successor respawn is still starting keeps no process.

A hard Stop (``stop_turn``) and a recycling ``reset`` that parked follow-ups both
start a successor in the background (``_respawn_as``) so the next message finds a
warm session. A close that lands while that start is in flight -- ``remove`` (the
tab close, ``session_close``) or ``destroy`` (a history delete) -- finds no
session to end. The successor must not then register under the closed key, which
would keep a live agent process for a chat that is gone.

Each case counts the sessions left under the key once every background task has
settled, and the providers spawned and shut down. A successor's start waits on an
event, so the close lands inside it on a signal, never on a clock.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest

from kiro_crew import session_lifecycle
from kiro_crew.config import KiroCrewConfig
from kiro_crew.session import SessionManager
from kiro_crew.testing.wait import async_wait_until, await_until

KEY = "dashboard:worker-1"
CHANNEL_KEY = "telegram:dm:1:2"


@pytest.fixture(autouse=True)
def _no_parked_entries():
    session_lifecycle._parked_queue.clear()
    yield
    session_lifecycle._parked_queue.clear()


class _Factory:
    """Providers whose cancel is never acknowledged; a successor's start waits on ``gate``."""

    def __init__(self) -> None:
        self.gate = asyncio.Event()
        self.starting = asyncio.Event()
        self.providers: list[Any] = []
        self.late_write = lambda: None  # what the successor's registration writes
        # Set to hold the first provider's cancel or shutdown until released.
        self.hold: str = ""
        self.held = asyncio.Event()
        self.release_hold = asyncio.Event()
        # Providers from this index on start at once, ahead of a gated successor.
        self.free_from: int | None = None

    def __call__(self, session_key=None, agent=None, channel_id=None, **kwargs):
        provider = AsyncMock()
        provider.context_usage_pct = lambda: 0.0
        provider.has_active_turn = lambda: False
        provider.cancel = AsyncMock(return_value="timeout")
        provider.runtime_abort_target = lambda: None
        successor = bool(self.providers)
        gated = successor and (self.free_from is None or len(self.providers) < self.free_from)
        self.providers.append(provider)

        async def start() -> None:
            if not successor:
                return
            if gated:
                self.starting.set()
                await self.gate.wait()
            self.late_write()

        provider.start = start
        if not successor and self.hold:

            async def held(*_args: Any, **_kwargs: Any) -> str:
                self.held.set()
                await self.release_hold.wait()
                return "timeout"

            setattr(provider, self.hold, held)
        return provider


async def _settle(manager: SessionManager) -> None:
    await async_wait_until(
        lambda: not manager._background_tasks,
        describe=lambda: f"background tasks still running: {manager._background_tasks!r}",
    )


def _state(manager: SessionManager) -> Any:
    return manager._lifecycle_boundary().state


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "verbs", [("remove",), ("destroy",), ("remove", "destroy"), ("destroy", "remove")]
)
async def test_a_close_during_the_hard_stop_respawn_leaves_no_session(verbs) -> None:
    factory = _Factory()
    manager = SessionManager(KiroCrewConfig(), provider_factory=factory)
    factory.late_write = lambda: manager._session_map.set(KEY, "sid-of-the-closed-chat")
    try:
        await manager.get_or_create(KEY)  # a turn holds the chat
        assert await manager.stop_turn(KEY, preserve_queue=True) == "hard"
        await await_until(factory.starting, what="the hard Stop's successor start")
        for verb in verbs:
            await getattr(manager, verb)(KEY)  # the close finds no session to end
        factory.gate.set()
        await _settle(manager)
        assert len(factory.providers) == 2
        assert KEY not in manager._sessions, f"the successor started for a chat closed by {verbs}"
        assert factory.providers[1].shutdown.await_count == 1
        if "destroy" in verbs:
            assert not manager._session_map.has_hint(KEY), "the deleted chat is mapped again"
        assert _state(manager).respawns == {}
        assert _state(manager).closed_respawns == {}
    finally:
        factory.gate.set()
        await manager.close_all()


@pytest.mark.asyncio
async def test_a_successor_and_any_other_start_are_in_flight_until_they_end() -> None:
    """What ``GET /v1/crew/owner/bots/{slug}/health`` asks before it says ``idle``."""
    factory = _Factory()
    manager = SessionManager(KiroCrewConfig(), provider_factory=factory)
    cold = None
    try:
        await manager.get_or_create(KEY)
        assert not manager.start_in_flight(KEY)
        # The successor's task has not run yet, so no allocation holds the key.
        assert await manager.stop_turn(KEY, preserve_queue=True) == "hard"
        assert not manager._has_allocation_reservation(KEY)
        assert manager.start_in_flight(KEY)
        factory.gate.set()
        await _settle(manager)
        assert not manager.start_in_flight(KEY)
        # A first start is no successor: only the allocation holds its key.
        factory.gate.clear()
        factory.starting.clear()
        cold = asyncio.create_task(manager.get_or_create(CHANNEL_KEY))
        await await_until(factory.starting, what="the first start")
        assert _state(manager).respawns == {}
        assert manager.start_in_flight(CHANNEL_KEY)
        factory.gate.set()
        await await_until(cold, what="the first start's end")
        assert not manager.start_in_flight(CHANNEL_KEY)
    finally:
        factory.gate.set()
        if cold is not None:
            await asyncio.gather(cold, return_exceptions=True)
        await manager.close_all()


@pytest.mark.asyncio
async def test_a_close_before_the_respawn_runs_starts_nothing() -> None:
    factory = _Factory()
    manager = SessionManager(KiroCrewConfig(), provider_factory=factory)
    try:
        await manager.get_or_create(KEY)
        # The close lands before the background respawn task has run at all.
        assert await manager.stop_turn(KEY, preserve_queue=True) == "hard"
        await manager.remove(KEY)
        factory.gate.set()
        await _settle(manager)
        assert KEY not in manager._sessions
        assert len(factory.providers) == 1, "a successor was spawned for a closed chat"
        assert _state(manager).closed_respawns == {}
    finally:
        factory.gate.set()
        await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize(("verb", "parked_after"), [("remove", ["ts-2"]), ("destroy", [])])
async def test_a_close_during_the_rescued_respawn_keeps_the_rule_for_parked_follow_ups(
    verb: str, parked_after: list[str]
) -> None:
    """``remove`` leaves the follow-up parked for the key's next session; ``destroy``
    drops it. Either way no session is left under the closed key."""
    factory = _Factory()
    manager = SessionManager(KiroCrewConfig(), provider_factory=factory)
    try:
        await manager.get_or_create(CHANNEL_KEY)
        key = manager._fold_key(CHANNEL_KEY)
        manager.release(key)
        assert manager.enqueue(key, "ts-2", "a follow-up sent while the turn ran", force=True)
        await manager.reset(CHANNEL_KEY)
        await await_until(factory.starting, what="the rescued respawn's start")
        await getattr(manager, verb)(CHANNEL_KEY)
        factory.gate.set()
        await _settle(manager)
        assert key not in manager._sessions, f"the successor started for a chat closed by {verb}"
        assert factory.providers[1].shutdown.await_count == 1
        parked = [entry[0] for entry in session_lifecycle._parked_queue.get(key, [])]
        assert parked == parked_after
        await manager.get_or_create(CHANNEL_KEY)
        try:
            assert [entry[0] for entry in manager._sessions[key].queue] == parked_after
        finally:
            manager.release(key)
    finally:
        factory.gate.set()
        await manager.close_all()


@pytest.mark.asyncio
async def test_an_open_chat_still_gets_its_warm_successor() -> None:
    factory = _Factory()
    manager = SessionManager(KiroCrewConfig(), provider_factory=factory)
    try:
        await manager.get_or_create(KEY)
        assert await manager.stop_turn(KEY, preserve_queue=True) == "hard"
        factory.gate.set()
        await _settle(manager)
        session = manager._sessions[KEY]
        assert session.provider is factory.providers[1]
        assert not session.semaphore.locked()
        # The record of a respawn lives exactly as long as its task.
        assert getattr(_state(manager), "respawns", {}) == {}
    finally:
        await manager.close_all()


@pytest.mark.asyncio
async def test_a_chat_reopened_during_the_late_start_keeps_its_own_turn() -> None:
    """A message to the reopened chat while the unwanted successor starts gets a session
    whose permit it holds alone: the successor's removal does not unlock it."""
    factory = _Factory()
    manager = SessionManager(KiroCrewConfig(), provider_factory=factory)
    try:
        await manager.get_or_create(KEY)
        assert await manager.stop_turn(KEY, preserve_queue=True) == "hard"
        await await_until(factory.starting, what="the hard Stop's successor start")
        await manager.remove(KEY)
        claimed = asyncio.Event()
        finish = asyncio.Event()

        async def next_turn() -> Any:
            provider, _is_new, _resumed = await manager.get_or_create(KEY)
            claimed.set()
            await finish.wait()
            manager.release(KEY)
            return provider

        turn = asyncio.create_task(next_turn())
        factory.gate.set()
        await await_until(claimed, what="the reopened chat's claim")
        assert manager._sessions[KEY].semaphore.locked(), "the reopened chat's permit was freed"
        finish.set()
        provider = await turn
        await _settle(manager)
        assert manager._sessions[KEY].provider is provider
        assert not manager._sessions[KEY].semaphore.locked()
    finally:
        factory.gate.set()
        await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("hold", ["cancel", "shutdown"])
@pytest.mark.parametrize("verb", ["remove", "destroy"])
async def test_a_close_during_the_stop_itself_starts_no_successor(hold: str, verb: str) -> None:
    """Closed while the Stop still waits on the turn's cancel, or while its reset
    stops the old process: the Stop finds the chat gone and starts nothing."""
    factory = _Factory()
    factory.hold = hold
    manager = SessionManager(KiroCrewConfig(), provider_factory=factory)
    try:
        await manager.get_or_create(KEY)
        stop = asyncio.create_task(manager.stop_turn(KEY, preserve_queue=True))
        await await_until(factory.held, what=f"the Stop's {hold}")
        await getattr(manager, verb)(KEY)
        factory.release_hold.set()
        assert await stop == "hard"
        factory.gate.set()
        await _settle(manager)
        assert KEY not in manager._sessions, f"a successor started for a chat closed by {verb}"
        assert len(factory.providers) == 1, "a successor was spawned for a closed chat"
        assert _state(manager).respawns == {}
    finally:
        factory.release_hold.set()
        factory.gate.set()
        await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", ["remove", "destroy"])
async def test_a_closed_respawn_parks_only_live_entries_with_its_pop(verb: str) -> None:
    """A closed respawn's own teardown parks the queue in the pop's lock hold, and an
    entry a mid-turn cancel marked stays behind to be unlinked, as a reset leaves it."""
    factory = _Factory()
    manager = SessionManager(KiroCrewConfig(), provider_factory=factory)
    state = _state(manager)
    me = asyncio.current_task()
    assert me is not None
    try:
        await manager.get_or_create(CHANNEL_KEY)
        key = manager._fold_key(CHANNEL_KEY)
        manager.release(key)
        assert manager.enqueue(key, "ts-kept", "kept", force=True)
        assert manager.enqueue(key, "ts-cancelled", "cancelled", force=True)
        manager._sessions[key].cancelled.add("ts-cancelled")
        state.closed_respawns[me] = verb == "destroy"
        await getattr(manager, verb)(CHANNEL_KEY)
        parked = [entry[0] for entry in session_lifecycle._parked_queue.get(key, [])]
        assert parked == ["ts-kept"]
    finally:
        state.closed_respawns.pop(me, None)
        await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", ["remove", "destroy"])
async def test_a_close_during_the_cancel_wait_parks_nothing_from_the_closed_chat(verb: str) -> None:
    """The close already took the session and its queue; the resumed Stop parks none of
    it for the key's next session (after a destroy that would answer a deleted chat)."""
    factory = _Factory()
    factory.hold = "cancel"
    manager = SessionManager(KiroCrewConfig(), provider_factory=factory)
    try:
        await manager.get_or_create(KEY)
        assert manager.enqueue(KEY, "ts-late", "queued during the turn", force=True)
        stop = asyncio.create_task(manager.stop_turn(KEY, preserve_queue=True))
        await await_until(factory.held, what="the Stop's cancel")
        await getattr(manager, verb)(KEY)
        factory.release_hold.set()
        assert await stop == "hard"
        await _settle(manager)
        assert not session_lifecycle._parked_queue.get(KEY), "the closed chat's queue was parked"
        assert factory.providers[0].shutdown.await_count == 1, "the closed session ended twice"
    finally:
        factory.release_hold.set()
        await manager.close_all()


@pytest.mark.asyncio
async def test_a_chat_reopened_during_the_cancel_wait_is_left_alone() -> None:
    """Closed and reopened while the Stop waits on the old turn's cancel: the resumed Stop
    neither resets the reopened chat's session nor starts a successor beside it."""
    factory = _Factory()
    factory.hold = "cancel"
    manager = SessionManager(KiroCrewConfig(), provider_factory=factory)
    try:
        await manager.get_or_create(KEY)
        stop = asyncio.create_task(manager.stop_turn(KEY, preserve_queue=True))
        await await_until(factory.held, what="the Stop's cancel")
        await manager.remove(KEY)
        reopen = asyncio.create_task(manager.get_or_create(KEY))
        await await_until(factory.starting, what="the reopened chat's start")
        factory.gate.set()
        reopened, _is_new, _resumed = await reopen
        factory.release_hold.set()
        assert await stop == "hard"
        await _settle(manager)
        assert manager._sessions[KEY].provider is reopened, "the Stop reset the reopened chat"
        assert reopened.shutdown.await_count == 0
        assert len(factory.providers) == 2, "a successor started beside the reopened chat"
        manager.release(KEY)
    finally:
        factory.release_hold.set()
        factory.gate.set()
        await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("via", ["reset", "hard-stop"])
async def test_a_close_during_the_resets_teardown_starts_no_rescued_successor(via: str) -> None:
    """Closed while a recycling reset (or a hard Stop's reset) still stops the old
    process, before it creates the rescued respawn: no successor starts, and the
    follow-up stays parked for the key's next session, as ``remove`` leaves it."""
    factory = _Factory()
    factory.hold = "shutdown"
    manager = SessionManager(KiroCrewConfig(), provider_factory=factory)
    try:
        await manager.get_or_create(CHANNEL_KEY)
        key = manager._fold_key(CHANNEL_KEY)
        if via == "reset":
            manager.release(key)
            assert manager.enqueue(key, "ts-2", "a follow-up sent while the turn ran", force=True)
            ending = asyncio.create_task(manager.reset(CHANNEL_KEY))
        else:
            real_abort = manager._send_abort_for_session

            async def abort_and_enqueue(k: str, session: Any) -> None:
                # Sent while the Stop aborts: still on the session at the reset's pop.
                assert manager.enqueue(key, "ts-2", "sent during the Stop", force=True)
                await real_abort(k, session)

            manager._send_abort_for_session = abort_and_enqueue  # type: ignore[method-assign]
            ending = asyncio.create_task(manager.stop_turn(CHANNEL_KEY, force=True))
        await await_until(factory.held, what="the old process's shutdown")
        await manager.remove(CHANNEL_KEY)
        factory.release_hold.set()
        await ending
        factory.gate.set()
        await _settle(manager)
        assert key not in manager._sessions, f"a successor started for a chat closed during {via}"
        assert len(factory.providers) == 1, "a successor was spawned for a closed chat"
        parked = [entry[0] for entry in session_lifecycle._parked_queue.get(key, [])]
        assert parked == ["ts-2"]
        assert _state(manager).respawns == {}
        assert _state(manager).closed_respawns == {}
    finally:
        factory.release_hold.set()
        factory.gate.set()
        await manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", ["remove", "destroy"])
async def test_a_prewarm_that_wins_over_a_closed_respawn_keeps_its_session(verb: str) -> None:
    """Closed during the Stop's successor start, then prewarmed again; the prewarm
    registers first. The closed respawn loses the race and must not end the session
    the prewarm registered, nor drop its mapping."""
    factory = _Factory()
    factory.free_from = 2
    manager = SessionManager(KiroCrewConfig(), provider_factory=factory)
    factory.late_write = lambda: manager._session_map.set(KEY, "sid-of-the-reopened-chat")
    try:
        await manager.get_or_create(KEY)
        assert await manager.stop_turn(KEY, preserve_queue=True) == "hard"
        await await_until(factory.starting, what="the hard Stop's successor start")
        await getattr(manager, verb)(KEY)
        prewarmed, is_new, _resumed = await manager.get_or_create(KEY, speculative=True)
        assert is_new
        assert prewarmed is factory.providers[2]
        manager.release(KEY)  # the prewarm's own claim ends; its observation stays unconsumed
        factory.gate.set()
        await _settle(manager)
        assert KEY in manager._sessions, "the closed respawn ended the prewarmed session"
        assert manager._sessions[KEY].provider is prewarmed
        assert prewarmed.shutdown.await_count == 0
        assert manager._session_map.has_hint(KEY), "the reopened chat's mapping was deleted"
        assert _state(manager).respawns == {}
    finally:
        factory.gate.set()
        await manager.close_all()


@pytest.mark.asyncio
async def test_a_close_all_during_the_closed_successors_teardown_still_shuts_it_down() -> None:
    """The closed respawn has taken its successor out of the registry and is ending it
    when the gateway shuts down: ``close_all`` cancels the respawn task, and the
    successor's process is still shut down before the task ends."""
    factory = _Factory()
    manager = SessionManager(KiroCrewConfig(), provider_factory=factory)
    lifecycle = manager._lifecycle_boundary()
    state = lifecycle.state
    real_cancel_children = lifecycle._cancel_parent_children
    entered = asyncio.Event()
    release = asyncio.Event()

    async def held(*args: Any, **kwargs: Any) -> Any:
        # Only the closed respawn's own teardown waits here, after its pop.
        if asyncio.current_task() in state.closed_respawns:
            entered.set()
            await release.wait()
        return await real_cancel_children(*args, **kwargs)

    lifecycle._cancel_parent_children = held  # type: ignore[method-assign]
    closing: asyncio.Task[None] | None = None
    try:
        await manager.get_or_create(KEY)
        assert await manager.stop_turn(KEY, preserve_queue=True) == "hard"
        await await_until(factory.starting, what="the hard Stop's successor start")
        (respawn,) = state.respawns[KEY]
        await manager.remove(KEY)
        factory.gate.set()
        await await_until(entered, what="the closed successor's teardown")
        assert KEY not in manager._sessions
        closing = asyncio.create_task(manager.close_all())
        await async_wait_until(
            lambda: respawn.cancelling() > 0 or respawn.done(),
            describe=lambda: "close_all has not cancelled the respawn",
        )
        release.set()
        await closing
        assert factory.providers[1].shutdown.await_count == 1, "the successor outlived shutdown"
    finally:
        release.set()
        factory.gate.set()
        if closing is None:
            await manager.close_all()
        else:
            await asyncio.gather(closing, return_exceptions=True)


class _EndingGate:
    """Holds a closed respawn's ending task at the registry lock until ``open``.

    The respawn task itself is never held, so its successor still registers."""

    def __init__(self, manager: SessionManager) -> None:
        self._state = _state(manager)
        self._lock = manager._lock
        self._real_acquire = self._lock.acquire
        self.waiting = asyncio.Event()
        self._opened = asyncio.Event()
        self.respawn: Any = None
        self._lock.acquire = self._acquire  # type: ignore[method-assign]

    async def _acquire(self) -> bool:
        me = asyncio.current_task()
        held = me is not self.respawn and me in self._state.closed_respawns
        if held and not self._opened.is_set():
            self.waiting.set()
            await self._opened.wait()
        return await self._real_acquire()

    def open(self) -> None:
        self._opened.set()

    def restore(self) -> None:
        self._opened.set()
        self._lock.acquire = self._real_acquire  # type: ignore[method-assign]


async def _hold_the_ending_after(manager: SessionManager, factory: _Factory, verb: str) -> Any:
    """Close the chat during the Stop's successor start, let the successor register,
    and return the gate once its ending waits for the lock."""
    gate = _EndingGate(manager)
    await manager.get_or_create(KEY)
    assert await manager.stop_turn(KEY, preserve_queue=True) == "hard"
    await await_until(factory.starting, what="the hard Stop's successor start")
    (gate.respawn,) = _state(manager).respawns[KEY]
    await getattr(manager, verb)(KEY)  # marks the in-flight respawn closed
    factory.gate.set()
    await await_until(gate.waiting, what="the closed successor's ending")
    assert manager._sessions[KEY].provider is factory.providers[1]
    return gate


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", ["remove", "destroy"])
async def test_a_reopen_registered_before_the_closed_successors_end_keeps_its_session(
    verb: str,
) -> None:
    """The closed respawn registers its successor and starts ending it, but another
    close and a reopen of the chat take the registry lock first: the close ends the
    successor and the reopen registers its own session. The ending that runs after
    them must leave the reopened chat's session, provider and mapping alone."""
    factory = _Factory()
    factory.free_from = 2
    manager = SessionManager(KiroCrewConfig(), provider_factory=factory)
    factory.late_write = lambda: manager._session_map.set(KEY, "sid-of-the-chat")
    gate: Any = None
    try:
        gate = await _hold_the_ending_after(manager, factory, verb)
        await getattr(manager, verb)(KEY)  # another close ends the successor
        reopened, is_new, _resumed = await manager.get_or_create(KEY)
        assert is_new and reopened is factory.providers[2]
        manager.release(KEY)
        gate.open()
        await _settle(manager)
        assert KEY in manager._sessions, "the closed successor's ending removed the reopened chat"
        assert manager._sessions[KEY].provider is reopened
        assert reopened.shutdown.await_count == 0, "the reopened chat's provider was shut down"
        assert manager._session_map.has_hint(KEY), "the reopened chat's mapping was deleted"
        assert factory.providers[1].shutdown.await_count == 1
        assert _state(manager).respawns == {}
        assert _state(manager).closed_respawns == {}
        assert _state(manager).successor_endings == {}
    finally:
        if gate is not None:
            gate.restore()
        factory.gate.set()
        await manager.close_all()


@pytest.mark.asyncio
async def test_a_claim_overlapping_the_ending_still_ends_the_deleted_chats_successor() -> None:
    """Deleted while the Stop's successor starts; a message claim for the key waits on
    the successor's permit when the ending runs. The ending still ends the successor:
    the claim is no newer session, so it does not keep the deleted chat's process."""
    factory = _Factory()
    manager = SessionManager(KiroCrewConfig(), provider_factory=factory)
    factory.late_write = lambda: (
        manager._session_map.set(KEY, "sid-of-the-deleted-chat")
        if len(factory.providers) == 2
        else None
    )
    gate: Any = None
    claim: asyncio.Task[Any] | None = None
    try:
        gate = await _hold_the_ending_after(manager, factory, "destroy")
        successor = manager._sessions[KEY]
        claim = asyncio.create_task(manager.get_or_create(KEY))
        await async_wait_until(
            lambda: manager._has_allocation_reservation(KEY),
            describe=lambda: "the claim holds no reservation",
        )
        gate.open()
        await async_wait_until(
            lambda: successor.provider.shutdown.await_count == 1,
            describe=lambda: "the deleted chat's successor is still running",
        )
        assert manager._sessions.get(KEY) is not successor
        assert not manager._session_map.has_hint(KEY), "the deleted chat is mapped again"
    finally:
        if gate is not None:
            gate.restore()
        factory.gate.set()
        if claim is not None:
            if claim.done() and not claim.cancelled() and claim.exception() is None:
                manager.release(KEY)
            else:
                claim.cancel()
                await asyncio.gather(claim, return_exceptions=True)
        await manager.close_all()


@pytest.mark.asyncio
async def test_a_close_after_the_delete_still_drops_the_successors_mapping() -> None:
    """Deleted while the Stop's successor starts; the successor registers, and a tab
    close ends it before the ending runs. The deleted chat keeps no mapping."""
    factory = _Factory()
    manager = SessionManager(KiroCrewConfig(), provider_factory=factory)
    factory.late_write = lambda: manager._session_map.set(KEY, "sid-of-the-deleted-chat")
    gate: Any = None
    try:
        gate = await _hold_the_ending_after(manager, factory, "destroy")
        await manager.remove(KEY)
        gate.open()
        await _settle(manager)
        assert KEY not in manager._sessions
        assert factory.providers[1].shutdown.await_count == 1
        assert not manager._session_map.has_hint(KEY), "the deleted chat is mapped again"
        assert _state(manager).successor_endings == {}
    finally:
        if gate is not None:
            gate.restore()
        factory.gate.set()
        await manager.close_all()
