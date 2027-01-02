"""A conductor's grant never ends its worker's background command.

The re-injection that brings a granted server closes the KAS session, which stops every
command it runs in the background. A grant is owed instead until none runs and the turn
that reports the last one is over; the worker is told what it waits for. A settings
change is applied as on main.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from test_kas_mcp_live_reinject import _SID, _handle, _provider, _runtime

from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.agent_sdk import grant_reinject_fabric as owed
from kiro_crew.dashboard import continue_mcp_grant, queue_edit_hold
from kiro_crew.dashboard.handlers import work_grant_mcp as grant
from kiro_crew.testing.wait import async_wait_until, finished

KEY = "worker-1"
JOB = "job-1"
TEXT = grant.granted_text(["slack"])
pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _on(_floor_monkeypatch):
    from kiro_crew.acp import session_provider_mcp_reinject

    _floor_monkeypatch.setattr(session_provider_mcp_reinject, "runtime_fabric_on", lambda: True)
    _floor_monkeypatch.setattr(bt, "STORE", type(bt.STORE)())
    _floor_monkeypatch.setattr(grant, "_FREE_LOOK_SECS", 0)

    async def drain(state, slot):
        return None

    _floor_monkeypatch.setattr(queue_edit_hold, "drain_if_idle", drain)


def _job(status: str = bt.STATUS_RUNNING) -> None:
    bt.STORE.upsert(_SID, bt.BACKEND_KAS, JOB, status=status)


def _reported() -> None:
    """The engine ran the turn that tells the model of the job's end."""
    bt.STORE.note_wake_notification(_SID, JOB)
    assert bt.STORE.note_wake_start(_SID)


def _world(busy: bool = False) -> SimpleNamespace:
    runtime = _runtime()
    provider = _provider(runtime, _handle(is_turn_active=busy))
    slot = SimpleNamespace(key=KEY, told=[], _queue=[])
    slot.queue_append = lambda text, kind=None: slot.told.append(
        text.removeprefix("[Automation notice] ")
    )
    looks: list[str] = []
    state = SimpleNamespace(
        _slots={KEY: slot},
        sessions=SimpleNamespace(get_provider=lambda key: looks.append(key) or provider),
        _background_tasks=set(),
    )
    return SimpleNamespace(runtime=runtime, provider=provider, slot=slot, state=state, looks=looks)


async def _looked_again(w: Any) -> None:
    """The follower has looked at the worker once more, start to end, and still waits."""
    seen = len(w.looks)
    await async_wait_until(lambda: len(w.looks) > seen + 1)


async def _grant(w: Any, text: str = TEXT) -> str:
    return await grant.deliver(w.state, w.slot, KEY, "kas", text, reload_row=grant.GRANTED_ROW)


async def test_the_command_runs_on_and_the_servers_come_at_the_first_turn_after_it():
    w = _world()
    _job()
    assert await _grant(w) == grant.AT_TURN_END
    await async_wait_until(lambda: w.slot.told == [TEXT + grant.WAITS_TEXT])

    await w.provider.apply_pending_mcp_reinjection()  # the turn that notice starts
    w.runtime.evict_session.assert_not_awaited()
    w.runtime.load_session.assert_not_awaited()

    _job(bt.STATUS_COMPLETED)
    await w.provider.apply_pending_mcp_reinjection()  # its report is still to come
    w.runtime.load_session.assert_not_awaited()
    assert len(w.slot.told) == 1

    _reported()
    await async_wait_until(lambda: len(w.slot.told) == 2)
    assert w.slot.told[1] == TEXT + grant.LOADED_TEXT
    await w.provider.apply_pending_mcp_reinjection()
    w.runtime.load_session.assert_awaited_once()
    await w.provider.apply_pending_mcp_reinjection()
    w.runtime.load_session.assert_awaited_once()


async def test_a_command_the_running_turn_leaves_behind_is_waited_for_too():
    w = _world(busy=True)
    assert await _grant(w) == grant.AT_TURN_END
    await _looked_again(w)
    assert w.slot.told == []

    _job()
    w.provider._handle.is_turn_active = False
    await async_wait_until(lambda: w.slot.told == [TEXT + grant.WAITS_TEXT])
    await w.provider.apply_pending_mcp_reinjection()
    w.runtime.evict_session.assert_not_awaited()


async def test_servers_a_turn_has_loaded_are_not_said_to_wait_for_its_command():
    w = _world(busy=True)
    await _grant(w)
    await w.provider.apply_pending_mcp_reinjection()  # the next turn begins and loads them
    w.runtime.load_session.assert_awaited_once()
    _job()  # it leaves a command behind it
    w.provider._handle.is_turn_active = False
    await finished(asyncio.gather(*w.state._background_tasks), "the notice")
    assert w.slot.told == [TEXT]


@pytest.mark.parametrize("loads", [True, False], ids=["loaded", "waits for the command"])
async def test_a_turn_that_is_still_loading_them_is_not_said_to_have_loaded_them(
    monkeypatch, loads
):
    """A settings change takes the grant's mark with its own, before its load is composed; one
    that only adds servers then waits for the command, and sets the mark again."""
    w = _world()
    _job()
    await _grant(w)
    waits = TEXT + grant.WAITS_TEXT
    await async_wait_until(lambda: w.slot.told == [waits])

    inner, begun, go = w.provider, asyncio.Event(), asyncio.Event()

    async def _apply(provider: Any) -> None:
        provider._mcp_reinject_pending = False
        begun.set()
        await go.wait()
        provider._mcp_reinject_pending = not loads

    from kiro_crew.acp import session_provider_mcp_reinject as reinject

    monkeypatch.setattr(reinject, "_apply_pending_mcp_reinjection", _apply)
    inner.mark_mcp_config_changed()
    turn = asyncio.ensure_future(inner.apply_pending_mcp_reinjection())
    try:
        await finished(begun.wait(), "the load's start")
        await _looked_again(w)
        assert w.slot.told == [waits]
    finally:
        go.set()
        await finished(turn, "the turn's load")
    if loads:
        await finished(asyncio.gather(*w.state._background_tasks), "the notice")
        assert w.slot.told == [waits, TEXT + grant.LOADED_TEXT]
        return
    await _looked_again(w)
    assert w.slot.told == [waits]
    _job(bt.STATUS_COMPLETED)
    _reported()
    await finished(asyncio.gather(*w.state._background_tasks), "the notice")
    assert w.slot.told == [waits, TEXT + grant.LOADED_TEXT]


async def test_the_turn_that_reports_the_command_is_not_cut():
    w = _world()
    _job()
    owed.owe(w.provider)
    _job(bt.STATUS_COMPLETED)
    _reported()
    bt.STORE.note_wake_running(_SID, True)
    await w.provider.apply_pending_mcp_reinjection()
    w.runtime.load_session.assert_not_awaited()

    bt.STORE.note_wake_running(_SID, False)
    await w.provider.apply_pending_mcp_reinjection()
    w.runtime.load_session.assert_awaited_once()


async def test_the_prompt_that_goes_on_from_a_failed_report_is_not_cut():
    w = _world()
    _job()
    owed.owe(w.provider)
    _job(bt.STATUS_COMPLETED)
    _reported()
    bt.STORE.note_wake_prompt(_SID, True)
    await w.provider.apply_pending_mcp_reinjection()
    w.runtime.load_session.assert_not_awaited()

    bt.STORE.note_wake_prompt(_SID, False)
    await w.provider.apply_pending_mcp_reinjection()
    w.runtime.load_session.assert_awaited_once()


async def test_a_turn_the_agent_started_that_nobody_read_is_not_cut():
    w = _world()
    w.provider.agent_turn_pending = lambda: True
    owed.owe(w.provider)
    await w.provider.apply_pending_mcp_reinjection()
    w.runtime.load_session.assert_not_awaited()

    w.provider.agent_turn_pending = lambda: False
    await w.provider.apply_pending_mcp_reinjection()
    w.runtime.load_session.assert_awaited_once()


async def test_a_settings_change_is_applied_at_once_and_pays_the_grant():
    w = _world()
    _job()
    owed.owe(w.provider)
    w.provider.mark_mcp_config_changed()
    await w.provider.apply_pending_mcp_reinjection()
    w.runtime.load_session.assert_awaited_once()
    _job(bt.STATUS_COMPLETED)
    _reported()
    await w.provider.apply_pending_mcp_reinjection()
    w.runtime.load_session.assert_awaited_once()


async def test_a_grant_taken_back_while_it_waits_is_not_told():
    w = _world(busy=True)
    await _grant(w)
    await _looked_again(w)
    grant._take_back(w.state, w.slot)
    w.provider._handle.is_turn_active = False
    await finished(asyncio.gather(*w.state._background_tasks), "the notice")
    assert w.slot.told == []


async def test_two_grants_while_the_worker_is_busy_are_each_told_once():
    w = _world(busy=True)
    other = grant.granted_text(["jira"])
    await _grant(w)
    await _grant(w, other)
    w.provider._handle.is_turn_active = False
    await finished(asyncio.gather(*w.state._background_tasks), "the notice")
    assert w.slot.told == [TEXT, other]
    assert grant._owed_notices(w.state) == {}


async def test_a_worker_that_closes_ends_the_wait():
    w = _world(busy=True)
    await _grant(w)
    await _looked_again(w)
    w.state._slots.clear()
    await finished(asyncio.gather(*w.state._background_tasks), "the notice")
    assert w.slot.told == []


async def test_a_continued_run_keeps_its_command_and_says_the_servers_come_later():
    w = _world()
    _job()
    assert continue_mcp_grant._mark_live(w.state, KEY, "kas") is False
    await w.provider.apply_pending_mcp_reinjection()
    w.runtime.evict_session.assert_not_awaited()

    _job(bt.STATUS_COMPLETED)
    _reported()
    assert continue_mcp_grant._mark_live(w.state, KEY, "kas") is True
    await w.provider.apply_pending_mcp_reinjection()
    w.runtime.load_session.assert_awaited_once()


async def test_a_host_that_does_not_re_inject_owes_nothing():
    provider = _provider(_runtime("kiro"))
    owed.owe(provider)
    assert getattr(provider, owed._OWED, False) is False
