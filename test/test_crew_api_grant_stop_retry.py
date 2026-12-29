"""A turn whose grant ended, was paused or ran out is stopped until it has really ended.

The first stop can have no effect: the engine takes it and the turn runs on, never answers
it, or the stop itself raises. Each way a grant's turn is stopped tries again. The routes
and ``stop_slot_turn`` are the real ones; the session manager's ``stop_turn`` is a stand-in.
"""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from test_crew_api_pause_stops_turns import _view
from test_crew_api_response_cancel import _compacting, _read, _Running, _running
from test_crew_api_responses import _hermetic_home  # noqa: F401  (autouse: its own data home)
from test_crew_api_responses import AS_OWNER
from test_crew_api_responses import client as _responses_client

from kiro_crew.dashboard import crew_api_grant_turn
from kiro_crew.dashboard import crew_api_response_background as backgrounds
from kiro_crew.dashboard import crew_api_response_cancel as cancel
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard.chat_handlers import stop_slot_turn
from kiro_crew.dashboard.crew_api_auth import APP_CREDENTIAL_APP_PREFIX
from kiro_crew.dashboard.crew_api_grant_turn import GrantTurn
from kiro_crew.dashboard.crew_api_response_records import STORE_KEY
from kiro_crew.testing.wait import async_wait_until, await_until

client = _responses_client  # the route fixture of the POST tests
GRANT = "grt_0123456789abcdef"
DELETED = {"id": GRANT, "object": "grant", "deleted": True}


@pytest.fixture(autouse=True)
def _soon(_floor_monkeypatch) -> None:
    _floor_monkeypatch.setattr(  # flake-ok: a pause, no deadline
        cancel, "STOP_RETRY_SECS", 0.01, raising=False
    )
    _floor_monkeypatch.setattr(  # flake-ok: a pause, no deadline
        cancel, "STOP_RETRY_MAX_SECS", 0.02, raising=False
    )


@pytest.fixture
def _no_budget(monkeypatch) -> None:
    """No wait for a stop: every stop is past the cancel-acknowledgement budget."""
    monkeypatch.setattr(  # flake-ok: no wait is the case; the turn ends only when stopped
        cancel, "native_cancel_ack_timeout_secs", lambda: 0
    )


@pytest.fixture
def _long_budget(monkeypatch) -> None:
    """A budget no test outlasts: a wait for one turn holds up what comes after it."""
    monkeypatch.setattr(  # flake-ok: a bound the test must not reach, no deadline
        cancel, "native_cancel_ack_timeout_secs", lambda: 3600.0
    )


@pytest.fixture
def grants(monkeypatch) -> Mock:
    store = Mock(spec=["revoke_grant", "update", "ends_at"])
    store.revoke_grant.return_value = True
    store.update.return_value = (_view(), True)
    store.ends_at.return_value = 0
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    return store


async def _revoke(client, _running: _Running) -> None:
    answer = await client.delete(f"/v1/crew/owner/grants/{GRANT}", headers=AS_OWNER)
    assert (answer.status, await answer.json()) == (200, DELETED)


async def _pause(client, _running: _Running) -> None:
    answer = await client.patch(
        f"/v1/crew/owner/grants/{GRANT}", json={"status": "paused"}, headers=AS_OWNER
    )
    assert answer.status == 200
    assert (await answer.json())["status"] == "paused"


async def _run_out(client, running: _Running) -> None:
    store = client.app[STORE_KEY]
    remote = SimpleNamespace(grant_id=GRANT, expires_at=0)
    await responses._stop_when_expired(client.state, store, store.live[running.id], remote)


WAYS = [_revoke, _pause, _run_out]


class _Engine:
    """The session manager's stop: *first* is what the first call does, and a later one
    ends the turn once :attr:`ends` is set."""

    def __init__(self, running: _Running, first: str) -> None:
        self.running, self.first = running, first
        self.forced: list[bool] = []
        self.ends = asyncio.Event()
        sessions = running.client.state.sessions
        sessions.stop_turn = self
        sessions.compaction_in_flight = lambda _key: False

    async def __call__(self, _key: str, *, force: bool = False, **kwargs: Any) -> str:
        self.forced.append(force)
        if len(self.forced) == 1:
            if self.first == "raises":
                raise RuntimeError("the stop failed")
            if self.first == "taken":  # acknowledged, and the turn runs on
                await (kwargs.get("on_soft") or kwargs["on_hard"])()
            return "hard" if force else "soft"
        await self.ends.wait()
        self.running.slot.task.cancel()
        return "hard" if force else "soft"


async def _stopped_once(client, first: str) -> tuple[_Running, _Engine]:
    running = await _running(client)
    running.slot._app = f"{APP_CREDENTIAL_APP_PREFIX}{GRANT}"
    return running, _Engine(running, first)


def _stop_cards(slot: Any) -> list[str]:
    """The id of each stop card in the transcript of *slot*."""
    cards = []
    for msg in slot.messages:
        try:
            cards.append(json.loads(msg.get("cls") or "null"))
        except ValueError:  # a row of another kind
            continue
    return [
        card["id"] for card in cards if isinstance(card, dict) and card.get("kind") == "stop_event"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["taken", "raises"])
@pytest.mark.parametrize("way", WAYS)
async def test_a_stop_without_effect_is_tried_again_until_the_turn_has_ended(
    client, grants, _no_budget, way, first
) -> None:
    running, engine = await _stopped_once(client, first)
    await way(client, running)
    await async_wait_until(lambda: len(engine.forced) > 1)
    # Nothing says it stopped while it runs.
    assert client.app[STORE_KEY].live[running.id]["response"]["status"] == "in_progress"
    # Past the budget too, the stop is the cooperative one: the session escalates its own.
    assert engine.forced == [False, False]
    if first == "raises":
        # The stop that raised gave its claim back, and the next one re-armed its card.
        assert len(_stop_cards(running.slot)) == 1
    engine.ends.set()
    assert (await running.answer())["status"] == "cancelled"
    assert (await _read(client, running.id))["status"] == "cancelled"
    assert client.app[STORE_KEY].live == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["taken", "raises"])
async def test_a_compacting_turn_is_stopped_forced_each_time(
    client, grants, _no_budget, first
) -> None:
    """A forced stop that raises gives back its own kill, so the next one is made."""
    running, engine = await _stopped_once(client, first)
    _compacting(client)
    await _revoke(client, running)
    await async_wait_until(lambda: len(engine.forced) > 1)
    engine.ends.set()
    assert (await running.answer())["status"] == "cancelled"
    assert engine.forced[:2] == [True, True]


@pytest.mark.asyncio
async def test_a_forced_stop_that_raises_over_a_pending_one_is_made_again(
    client, grants, _no_budget
) -> None:
    running, engine = await _stopped_once(client, "raises")
    running.slot._stop_state = "soft_pending"  # the owner's first press, still at work
    _compacting(client)
    client.state.sessions.stop_turn = engine
    engine.ends.set()
    await _revoke(client, running)
    assert (await running.answer())["status"] == "cancelled"
    assert engine.forced == [True, True]


@pytest.mark.asyncio
async def test_the_owners_kill_is_not_given_back_by_a_stop_that_raises(
    client, grants, caplog
) -> None:
    running = await _running(client)
    running.slot._app = f"{APP_CREDENTIAL_APP_PREFIX}{GRANT}"
    client.state.sessions.compaction_in_flight = lambda _key: False
    reached, fail, kill = asyncio.Event(), asyncio.Event(), asyncio.Event()
    kills: list[bool] = []

    async def _stop_turn(_key: str, *, force: bool = False, **_kwargs: Any) -> str:
        if not force:
            reached.set()
            await fail.wait()
            raise RuntimeError("the stop failed")
        kills.append(force)
        await kill.wait()
        running.slot.task.cancel()
        return "hard"

    client.state.sessions.stop_turn = _stop_turn
    revoking = asyncio.ensure_future(_revoke(client, running))
    await await_until(reached, what="the grant's stop")
    # The owner presses Stop again: that kill is the owner's.
    pressing = asyncio.ensure_future(stop_slot_turn(client.state, running.slot))
    await async_wait_until(lambda: kills == [True])
    fail.set()
    await async_wait_until(lambda: "could not stop a turn of an ended local grant" in caplog.text)
    assert running.slot._stop_state == "killing"
    kill.set()
    await await_until(pressing, what="the owner's kill")
    await await_until(revoking, what="the revoke")
    assert (await running.answer())["status"] == "cancelled"
    assert kills == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("way", WAYS)
async def test_a_turn_with_time_left_is_asked_again_and_not_killed(client, grants, way) -> None:
    running, engine = await _stopped_once(client, "taken")
    engine.ends.set()
    await way(client, running)
    assert (await running.answer())["status"] == "cancelled"
    assert engine.forced == [False, False]


# -- the stop alone ------------------------------------------------------------------------


def _entry(key: str, grant: str = GRANT) -> dict[str, Any]:
    slot = SimpleNamespace(key=key, _app=f"{APP_CREDENTIAL_APP_PREFIX}{grant}", turn_running=True)
    return {"slot": slot, "stream": None, "ended": asyncio.get_running_loop().create_future()}


def _stops(monkeypatch, stop: Any) -> list[str]:
    asked: list[str] = []

    async def _stop(_state, _request, key, _stop_turn, *, refused=None) -> None:
        asked.append(key)
        await stop(key, asked.count(key))

    monkeypatch.setattr(cancel, "stop_turn_refusing_its_approvals", _stop)
    return asked


async def _stop_all(state: Any, *entries: dict[str, Any]) -> int:
    store = SimpleNamespace(live={})
    return await cancel._stop_turns_of_grant(state, store, GRANT, entries=list(entries))


def _loops(monkeypatch, entry: dict[str, Any]) -> list[float]:
    """Each pause of the retry of *entry*'s turn, from here on."""
    waits: list[float] = []
    wait = asyncio.wait

    async def _wait(of: Any, *, timeout: float | None = None) -> Any:
        if of == {entry["ended"]}:
            waits.append(timeout or 0)
        return await wait(of, timeout=timeout)

    monkeypatch.setattr(cancel, "asyncio", SimpleNamespace(**{**vars(asyncio), "wait": _wait}))
    return waits


@pytest.mark.asyncio
async def test_a_stop_that_hangs_holds_up_no_other_turn_and_is_not_stacked(
    monkeypatch, _no_budget
) -> None:
    hung, other = _entry("resp-hung"), _entry("resp-other")
    never = asyncio.Event()

    async def _stop(key: str, times: int) -> None:
        if key == "resp-hung":
            await never.wait()
        (hung if key == "resp-hung" else other)["ended"].set_result(None)

    asked = _stops(monkeypatch, _stop)
    loops = _loops(monkeypatch, hung)
    assert await _stop_all(None, hung, other) == 2
    await await_until(other["ended"], what="the other turn's stop")
    await async_wait_until(lambda: len(loops) > 3)
    # The retry waits for the stop still at work.
    assert (asked.count("resp-hung"), asked.count("resp-other")) == (1, 1)
    never.set()
    await await_until(hung["ended"], what="the hung stop")


@pytest.mark.asyncio
async def test_a_turn_stopped_twice_is_tried_again_by_one_of_them(monkeypatch, _no_budget) -> None:
    entry = _entry("resp-a")
    started: list[Any] = []
    retry = cancel._stop_until_ended

    async def _counted(*args: Any) -> None:
        started.append(args)
        await retry(*args)

    async def _stop(_key: str, times: int) -> None:
        if times == 4:
            entry["ended"].set_result(None)

    monkeypatch.setattr(cancel, "_stop_until_ended", _counted)
    asked = _stops(monkeypatch, _stop)
    assert await _stop_all(None, entry) == await _stop_all(None, entry) == 1
    await await_until(entry["ended"], what="the end of the turn")
    assert (len(started), len(asked)) == (1, 4)


@pytest.mark.asyncio
async def test_a_gateway_that_stops_tries_no_more(monkeypatch, _no_budget) -> None:
    entry = _entry("resp-a")

    async def _stop(_key: str, _times: int) -> None:
        return None

    asked = _stops(monkeypatch, _stop)
    state = SimpleNamespace(_crew_api_bot_wakes=SimpleNamespace(stopping=True))
    tried = asyncio.get_running_loop().create_future()
    tried.set_result(None)
    retrying = asyncio.ensure_future(cancel._stop_until_ended(state, None, entry, tried))
    await await_until(retrying, what="the end of the retry")
    assert asked == [] and not entry["ended"].done()


@pytest.mark.asyncio
async def test_a_turn_between_two_attempts_is_not_stopped_again(monkeypatch, _no_budget) -> None:
    entry = _entry("resp-a")
    entry["slot"].turn_running = False
    waits: list[float] = []
    wait = asyncio.wait

    async def _wait(of: Any, *, timeout: float | None = None) -> Any:
        waits.append(timeout or 0)
        if len(waits) == 4:
            entry["ended"].set_result(None)
        return await wait(of, timeout=timeout)

    async def _stop(_key: str, _times: int) -> None:
        return None

    asked = _stops(monkeypatch, _stop)
    monkeypatch.setattr(cancel, "asyncio", SimpleNamespace(**{**vars(asyncio), "wait": _wait}))
    tried = asyncio.get_running_loop().create_future()
    tried.set_result(None)
    await cancel._stop_until_ended(None, None, entry, tried)
    assert asked == []
    # Twice as long each time, up to the limit.
    assert waits == [0.01, 0.02, 0.02, 0.02]


# -- every turn's first stop before any wait --------------------------------------------------


def _hangs_first(
    monkeypatch, first: str
) -> tuple[list[str], asyncio.Event, dict[str, asyncio.Future[None]]]:
    """The stop of *first* hangs until the event is set; each stop ends its turn, whose
    ``ended`` the caller puts in the dict."""
    release = asyncio.Event()
    ended: dict[str, asyncio.Future[None]] = {}

    async def _stop(key: str, _times: int) -> None:
        if key == first:
            await release.wait()
        if not ended[key].done():
            ended[key].set_result(None)

    asked = _stops(monkeypatch, _stop)
    return asked, release, ended


def _no_grant(monkeypatch) -> None:
    grants = SimpleNamespace(_working_grant=lambda _grant_id: None)
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: grants)


@pytest.mark.asyncio
async def test_the_sweep_starts_every_ended_grants_stop_before_it_waits(
    monkeypatch, _long_budget
) -> None:
    first, second = _entry("resp-a", "grt_aaaaaaaaaaaaaaaa"), _entry(
        "resp-b", "grt_bbbbbbbbbbbbbbbb"
    )
    asked, release, ended = _hangs_first(monkeypatch, "resp-a")
    ended.update({"resp-a": first["ended"], "resp-b": second["ended"]})
    _no_grant(monkeypatch)
    store = SimpleNamespace(live={"resp-a": first, "resp-b": second})
    state = SimpleNamespace(_crew_api_response_store=store)
    sweeping = asyncio.ensure_future(cancel.stop_ended_grant_turns(state))
    await async_wait_until(lambda: "resp-b" in asked)
    assert not sweeping.done()
    release.set()
    assert await await_until(sweeping, what="the sweep") == 2
    assert first[cancel.STOP_ASKED] and second[cancel.STOP_ASKED]
    assert backgrounds.LEASE_LOST not in first and backgrounds.LEASE_LOST not in second


@pytest.mark.asyncio
async def test_the_sweep_stops_the_withdrawn_turns_of_two_grants_side_by_side(
    monkeypatch, _long_budget
) -> None:
    first, second = _entry("resp-a", "grt_aaaaaaaaaaaaaaaa"), _entry(
        "resp-b", "grt_bbbbbbbbbbbbbbbb"
    )
    first[backgrounds.LEASED] = GrantTurn("grt_aaaaaaaaaaaaaaaa", "member-1", "read")
    second[backgrounds.LEASED] = GrantTurn("grt_bbbbbbbbbbbbbbbb", "member-1", "read")
    asked, release, ended = _hangs_first(monkeypatch, "resp-a")
    ended.update({"resp-a": first["ended"], "resp-b": second["ended"]})
    # Both grants work; each turn lost what it needs, so the sweep's ``stop_withdrawn``
    # stops them.
    grants = SimpleNamespace(_working_grant=lambda _grant_id: {"kind": "local"})
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: grants)
    monkeypatch.setattr(crew_api_grant_turn, "may_continue", lambda _turn: False)
    monkeypatch.setattr(crew_api_grant_turn, "ticks_unread", lambda _turn: False)
    store = SimpleNamespace(live={"resp-a": first, "resp-b": second})
    state = SimpleNamespace(_crew_api_response_store=store)
    stopping = asyncio.ensure_future(cancel.stop_ended_grant_turns(state))
    await async_wait_until(lambda: "resp-b" in asked)
    assert not stopping.done()
    release.set()
    assert await await_until(stopping, what="the stops") == 2
    assert first[backgrounds.LEASE_LOST] and second[backgrounds.LEASE_LOST]


@pytest.mark.asyncio
async def test_the_budget_is_read_off_the_loop_once_and_after_the_stops_start(
    monkeypatch,
) -> None:
    entries = [_entry("resp-a"), _entry("resp-b")]
    loop_thread = threading.get_ident()
    reads: list[tuple[bool, bool]] = []

    async def _stop(key: str, _times: int) -> None:
        next(e for e in entries if e["slot"].key == key)["ended"].set_result(None)

    _stops(monkeypatch, _stop)

    def _budget() -> float:
        started = all(entry.get(cancel.STOP_ASKED) for entry in entries)
        reads.append((threading.get_ident() != loop_thread, started))
        return 3600.0

    monkeypatch.setattr(  # flake-ok: a spy, the bound is not reached
        cancel, "native_cancel_ack_timeout_secs", _budget
    )
    assert await _stop_all(None, *entries) == 2
    assert reads == [(True, True)]
