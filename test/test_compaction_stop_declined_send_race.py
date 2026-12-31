"""A decline whose send outlives the compaction it declined arms nothing.

``decline_stop`` arms the presser's forcing marker only after the warning is
delivered, and ``clear_stop_declined`` drops a key's markers when its compaction
ends. A send still in flight when the compaction ends lands AFTER that clear, and
it must arm nothing: a marker for a compaction that is already over would make the
same person's FIRST Stop on the next compaction inside the window read as the
second press and hard-reset the session (conversation trimmed to an excerpt).
The first three tests drive the shared channel stop (Discord, Telegram, Teams) on
a real ``SessionManager`` with the decline window read on a frozen clock; the
warning send is held on an event, and the compaction's end is awaited by polling
``is_compacting``. The rest call ``decline_stop`` and ``clear_stop_declined``
directly with an explicit ``now``.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from compaction_stop_declined_helpers import _clear_channel_decline_markers  # noqa: F401
from compaction_stop_declined_helpers import KEY, _setup

from kiro_crew.session_lifecycle_parts import stop_decline
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until, await_until


def _queue() -> MagicMock:
    queue = MagicMock()
    queue.lock = asyncio.Lock()
    queue.finish_cancelled_locked = AsyncMock()
    return queue


def _count_stop_turn(mgr) -> list[dict]:
    calls: list[dict] = []
    real_stop_turn = mgr.stop_turn

    async def _counting_stop_turn(k, **kw):
        calls.append(kw)
        return await real_stop_turn(k, **kw)

    mgr.stop_turn = _counting_stop_turn
    return calls


async def _start_compaction(mgr, key, compact) -> None:
    provider = mgr._sessions[key].provider
    assert mgr._compaction._trigger_compaction(key, "test", 90.0, provider) is None
    await await_until(compact.started, what="the compaction starting")


async def _end_compaction(mgr, compact) -> None:
    compact.fail_with = RuntimeError("compaction reported no result")
    compact.release.set()
    await async_wait_until(lambda: not mgr.is_compacting(KEY), describe=lambda: "it ending")


async def _stop(mgr, deliver) -> str:
    from kiro_crew.messaging.commands import stop_running_turn

    return await stop_running_turn(
        mgr,
        KEY,
        queue=_queue(),
        surface=MagicMock(label="telegram"),
        owner="alice",
        deliver=deliver,
    )


@pytest.mark.asyncio
async def test_a_decline_delivered_after_its_compaction_ended_does_not_force_the_next(
    monkeypatch,
):
    from kiro_crew import session_lifecycle as sl
    from kiro_crew.messaging.commands import STOP_REPLY_COMPACTING

    ManualClock().install(monkeypatch, stop_decline)
    mgr, key, compact, _order, _notices = await _setup()
    await _start_compaction(mgr, key, compact)

    sending = asyncio.Event()
    may_land = asyncio.Event()

    async def _slow_deliver(text: str) -> int:
        sending.set()
        await may_land.wait()  # the transport's send is still in flight
        return 4242  # the id of the message that landed

    first = asyncio.ensure_future(_stop(mgr, _slow_deliver))
    await await_until(sending, what="the decline warning being sent")
    # Compaction A ends while the warning is still on the wire.
    await _end_compaction(mgr, compact)
    may_land.set()
    assert await await_until(first, what="the first stop returning") == STOP_REPLY_COMPACTING
    armed_after_a = list(sl._stop_declined_markers)

    # Compaction B starts inside the window (the one writer of the set).
    mgr._compaction._set_compacting(key, True)
    assert sl.compaction_in_flight(mgr, KEY) is True
    stop_turn_calls = _count_stop_turn(mgr)
    second = await _stop(mgr, AsyncMock(return_value=1))
    # Alice's first press on B is a first press: declined, nothing stopped.
    assert stop_turn_calls == [], (
        f"B's first press forced a stop: {stop_turn_calls!r}; "
        f"markers left armed after A ended: {armed_after_a!r}"
    )
    assert second == STOP_REPLY_COMPACTING
    assert armed_after_a == [], "a marker armed for a compaction that already ended"
    assert stop_decline._stop_declines_sending == {}
    mgr._compaction._set_compacting(key, False)
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_decline_delivered_while_its_compaction_still_runs_still_arms(monkeypatch):
    """The ordinary decline keeps its escalation, and the compaction's end clears it."""
    from kiro_crew import session_lifecycle as sl
    from kiro_crew.messaging.commands import STOP_REPLY_COMPACTING

    ManualClock().install(monkeypatch, stop_decline)
    mgr, key, compact, _order, _notices = await _setup()
    await _start_compaction(mgr, key, compact)
    assert await _stop(mgr, AsyncMock(return_value=1)) == STOP_REPLY_COMPACTING
    assert list(sl._stop_declined_markers) == [(KEY, "alice")]
    assert stop_decline._stop_declines_sending == {}
    await _end_compaction(mgr, compact)
    assert sl._stop_declined_markers == {}
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_second_press_inside_the_same_compaction_still_forces(monkeypatch):
    from kiro_crew.messaging.commands import STOP_REPLY_COMPACTING

    ManualClock().install(monkeypatch, stop_decline)
    mgr, key, compact, _order, _notices = await _setup()
    await _start_compaction(mgr, key, compact)
    assert await _stop(mgr, AsyncMock(return_value=1)) == STOP_REPLY_COMPACTING
    stop_turn_calls = _count_stop_turn(mgr)
    await _stop(mgr, AsyncMock(return_value=1))
    assert stop_turn_calls == [{"force": True, "preserve_queue": True}]
    compact.release.set()
    await mgr.close_all()


@pytest.mark.asyncio
async def test_two_sends_in_flight_for_one_presser_both_die_with_the_compaction():
    """Neither of a double tap's sends arms once its compaction ended; a send on
    another session's key is not that compaction's and still arms."""
    sending = [asyncio.Event() for _ in range(3)]
    may_land = asyncio.Event()

    def _deliver(i: int):
        async def _send() -> bool:
            sending[i].set()
            await may_land.wait()
            return True

        return _send

    keys = ["k", "k", "other"]
    sends = [
        asyncio.ensure_future(stop_decline.decline_stop(k, "u", _deliver(i), now=100.0))
        for i, k in enumerate(keys)
    ]
    for i in range(3):
        await await_until(sending[i], what=f"send {i} in flight")
    assert stop_decline.clear_stop_declined("k") == 0
    may_land.set()
    landed = [await await_until(s, what="the send returning") for s in sends]
    assert landed == [False, False, True]
    assert list(stop_decline._stop_declined_markers) == [("other", "u")]
    assert stop_decline._stop_declines_sending == {}


@pytest.mark.asyncio
async def test_a_send_that_raises_leaves_nothing_in_flight():
    async def _broken() -> bool:
        raise ConnectionError("transport down")

    with pytest.raises(ConnectionError):
        await stop_decline.decline_stop("k", "u", _broken, now=100.0)
    assert stop_decline._stop_declines_sending == {}
    assert stop_decline._stop_declined_markers == {}


@pytest.mark.asyncio
async def test_a_key_past_the_string_bound_is_still_refused_after_delivery():
    long_key = "k" * (stop_decline.STOP_DECLINED_KEY_MAX_CHARS + 1)
    armed = await stop_decline.decline_stop(long_key, "u", AsyncMock(return_value=True), now=100.0)
    assert armed is False, "a refused marker was reported as an armed escalation"
    assert stop_decline._stop_declines_sending == {}
    assert stop_decline._stop_declined_markers == {}
