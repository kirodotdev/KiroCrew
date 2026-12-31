"""A forced Stop whose successor cannot start keeps the queue in arrival order.

``force_stop_keeping_others`` detaches the queue at the press, and
``stop_turn(preserve_queue=True)`` parks any message admitted while the stop
awaits: it is newer than everything detached. When the successor then fails to
start (``hand_queue_to_successor``'s failure branch), or the reset raises after
its pop (``force_stop_keeping_others``' ``except`` branch), the entries kept
from the press are parked too. The next start that succeeds adopts what is
parked and must run the older messages before the newer one, the order the
success path gives ("the new entries go ahead of it, as they were queued
first"). The per-key and total bounds still evict the oldest entry.

Real ``SessionManager`` where the order comes from the stop itself; counts
entries and waits on the background tasks, never on a clock.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from compaction_stop_declined_helpers import _clear_channel_decline_markers  # noqa: F401
from compaction_stop_declined_helpers import KEY, _setup

from kiro_crew.testing.wait import async_wait_until


async def _background_settled(mgr) -> None:
    await async_wait_until(
        lambda: not mgr._background_tasks,
        describe=lambda: f"background tasks still running: {mgr._background_tasks!r}",
    )


async def _alice_and_bob_queued_carol_admitted_during_the_stop():
    """A manager whose key holds alice's and bob's messages, and whose stop
    admits carol's after the detach and before the reset's pop."""
    from kiro_crew.messaging.queue_drain import QUEUED_OWNER_KEY

    mgr, key, _compact, _order, _notices = await _setup()
    assert mgr.enqueue(key, "ts-a", "alice's", force=True, **{QUEUED_OWNER_KEY: "alice"})
    assert mgr.enqueue(
        key, "ts-b", "bob's, queued before the stop", force=True, **{QUEUED_OWNER_KEY: "bob"}
    )
    lifecycle = mgr._lifecycle_boundary()
    real_abort = lifecycle._send_abort_for_session

    async def _abort_then_admit(k, session):
        assert mgr.enqueue(
            key, "ts-c", "carol's, sent during the stop", force=True, **{QUEUED_OWNER_KEY: "carol"}
        )
        await real_abort(k, session)

    lifecycle._send_abort_for_session = _abort_then_admit  # type: ignore[method-assign]
    return mgr, key


@pytest.mark.asyncio
async def test_kept_entries_stay_ahead_of_a_late_admission_when_the_successor_fails():
    from kiro_crew import session_lifecycle as sl
    from kiro_crew.messaging.queue_drain import entries_queued_by
    from kiro_crew.session_lifecycle import force_stop_keeping_others

    mgr, key = await _alice_and_bob_queued_carol_admitted_during_the_stop()
    real_get_or_create = mgr.get_or_create
    failing = {"on": True}

    async def _get_or_create(k, **kw):
        if failing["on"]:
            raise RuntimeError("provider did not start")
        return await real_get_or_create(k, **kw)

    mgr.get_or_create = _get_or_create  # type: ignore[method-assign]
    try:
        assert await force_stop_keeping_others(mgr, KEY, entries_queued_by("alice")) is True
        await _background_settled(mgr)  # the hard stop's own respawn fails too
        assert key not in mgr._sessions

        # The provider starts again: the next ordinary allocation adopts the parked queue.
        failing["on"] = False
        await mgr.get_or_create(KEY)
        try:
            queued = [e[0] for e in mgr._sessions[key].queue]
        finally:
            mgr.release(key)
        assert key not in sl._parked_queue
        assert queued == ["ts-b", "ts-c"], (
            "bob's message, queued before the Stop, must run before carol's, sent during it; "
            f"the successor's queue is {queued}"
        )
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_reset_that_raises_after_its_pop_parks_the_kept_entries_first():
    """The ``except`` branch: the old provider's shutdown raises, so the reset
    raises after popping the session and the detached entries are parked ahead of
    carol's newer one. Alice's own entry is kept on this branch because the stop
    raised."""
    from kiro_crew import session_lifecycle as sl
    from kiro_crew.messaging.queue_drain import entries_queued_by
    from kiro_crew.session_lifecycle import force_stop_keeping_others

    mgr, key = await _alice_and_bob_queued_carol_admitted_during_the_stop()
    mgr._sessions[key].provider.shutdown.side_effect = RuntimeError("shutdown raised")
    try:
        with pytest.raises(RuntimeError, match="shutdown raised"):
            await force_stop_keeping_others(mgr, KEY, entries_queued_by("alice"))
        assert key not in mgr._sessions
        assert [e[0] for e in sl._parked_queue[key]] == ["ts-a", "ts-b", "ts-c"]
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
async def test_a_successor_that_starts_gets_the_kept_entries_ahead_of_the_late_one():
    """The success path's order, which the failure paths now match, is unchanged."""
    from kiro_crew.messaging.queue_drain import entries_queued_by
    from kiro_crew.session_lifecycle import force_stop_keeping_others

    mgr, key = await _alice_and_bob_queued_carol_admitted_during_the_stop()
    try:
        assert await force_stop_keeping_others(mgr, KEY, entries_queued_by("alice")) is True
        assert [e[0] for e in mgr._sessions[key].queue] == ["ts-b", "ts-c"]
    finally:
        await mgr.close_all()


@pytest.mark.asyncio
async def test_the_bounds_still_evict_the_oldest_when_kept_entries_go_ahead():
    """Re-parked ahead of what was parked, the kept entries are the oldest of the
    key, so the per-key bound evicts them first; the total bound still evicts
    the oldest key's entries before this key's."""
    from kiro_crew import session_lifecycle as sl

    sessions = MagicMock()
    sessions._fold_key = lambda k: k
    sessions.get_or_create = AsyncMock(side_effect=RuntimeError("provider did not start"))
    late = tuple((f"late-{i}", "x", {}) for i in range(sl.PARKED_QUEUE_MAX))
    sl._park_queue(sessions, "k", late)
    kept = (("kept-0", "x", {}), ("kept-1", "x", {}))
    assert await sl.hand_queue_to_successor(sessions, "k", kept) is False
    assert [e[0] for e in sl._parked_queue["k"]] == [e[0] for e in late]
    assert sessions.clear_queue.call_count == 2, "the evicted entries' files were unlinked"

    sl._parked_queue.clear()
    sessions.clear_queue.reset_mock()
    # Other keys fill the store to one short of the total, parked before this key's.
    per_key = sl.PARKED_QUEUE_MAX
    left = sl.PARKED_QUEUE_TOTAL_MAX - 1
    i = 0
    while left:
        n = min(per_key, left)
        sl._park_queue(sessions, f"o{i}", tuple((f"o{i}-{j}", "x", {}) for j in range(n)))
        left -= n
        i += 1
    sl._park_queue(sessions, "k", (("late-0", "x", {}),))
    assert await sl.hand_queue_to_successor(sessions, "k", kept) is False
    assert [e[0] for e in sl._parked_queue["k"]] == ["kept-0", "kept-1", "late-0"]
    assert [e[0] for e in sl._parked_queue["o0"]][:1] == ["o0-2"], "the oldest key's evicted"
    assert sessions.clear_queue.call_count == 2


@pytest.mark.parametrize("ahead", [False, True])
def test_parking_ahead_moves_the_key_to_the_end_as_appending_does(ahead):
    """The total bound evicts by key age. Parking ahead moves the key to the end
    of the store exactly as the append path (``ahead=False``) does, so the same
    entries are evicted either way: the oldest key's, never this key's."""
    from kiro_crew import session_lifecycle as sl

    sessions = MagicMock()
    sessions._fold_key = lambda k: k
    sl._park_queue(sessions, "k", (("late-0", "x", {}),))
    per_key = sl.PARKED_QUEUE_MAX
    left = sl.PARKED_QUEUE_TOTAL_MAX - 1
    i = 0
    while left:
        n = min(per_key, left)
        sl._park_queue(sessions, f"j{i}", tuple((f"j{i}-{j}", "x", {}) for j in range(n)))
        left -= n
        i += 1
    kept = (("kept-0", "x", {}), ("kept-1", "x", {}))
    # Without the keyword this is the append path exactly as main runs it.
    sl._park_queue(sessions, "k", kept, **({"ahead": True} if ahead else {}))
    assert list(sl._parked_queue)[-1] == "k"
    evicted = [c.kwargs["only"][0][0] for c in sessions.clear_queue.call_args_list]
    assert evicted == ["j0-0", "j0-1"]
    assert len(sl._parked_queue["k"]) == 3
