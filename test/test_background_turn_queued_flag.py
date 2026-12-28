"""A send that waits for a background-turn permit says so on its session.

At the unattended-turn cap a turn QUEUES inside ``DashboardState.run_background_turn``,
and the session reads ``running: true`` the whole time. ``background_queued`` is the
per-session answer to "has this turn started": true while it waits for a permit, false
once it takes one, gives up or is cancelled. The app sends below go through the real
``POST /api/chat?ws=1``; the app reads its slot through the real
``GET /api/chat/slots/{slot}``, and the owner reads the row through the real
``GET /api/chat/slots``.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_mode_security_helpers import (  # noqa: F401 -- fixtures are requested by name
    _app_request,
    _hermetic_home,
    _isolate_safety_override,
    state_fixture,
)
from chat_test_helpers import _make_app

from kiro_crew.dashboard.chat_handlers import api_chat, api_chat_slot_detail
from kiro_crew.dashboard.slot_ownership import slot_ownership_middleware
from kiro_crew.testing.wait import async_wait_until, await_until

_GRANT_CHECK = "kiro_crew.apps.permissions.app_can_manage_session_approvals"


class _Clients:
    """The app that owns the slots, and the owner, against one state."""

    def __init__(self, state) -> None:
        app = web.Application(middlewares=[_app_request, slot_ownership_middleware])
        app["state"] = state
        app.router.add_post("/api/chat", api_chat)
        app.router.add_get("/api/chat/slots/{slot}", api_chat_slot_detail)
        self.app = TestClient(TestServer(app))
        self.owner = TestClient(TestServer(_make_app(state)))

    async def __aenter__(self) -> _Clients:
        await self.app.start_server()
        await self.owner.start_server()
        return self

    async def __aexit__(self, *_exc) -> None:
        await self.app.close()
        await self.owner.close()

    async def send(self) -> None:
        resp = await self.app.post("/api/chat?ws=1", json={"slot": "s1", "message": "hi"})
        assert resp.status == 200, await resp.text()

    async def flags(self, key: str) -> tuple[dict, dict]:
        """The app's slot read, and the owner's list row for the slot."""
        detail = await (await self.app.get(f"/api/chat/slots/{key}")).json()
        listed = await (await self.owner.get("/api/chat/slots")).json()
        rows = listed["slots"] if isinstance(listed, dict) else listed
        (row,) = [r for r in rows if r["key"] == key]
        return detail, row


class _Runner:
    """Stands in for ``_run_chat``: records what its slot reads once the turn starts."""

    def __init__(self, pushed: list | None = None, *, hold: bool = False) -> None:
        self.pushed = pushed
        self.hold = hold
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.read_at_start: dict | None = None
        self.last_push_at_start: object = "no push"

    async def __call__(self, _state, slot, _message: str, **_kwargs) -> None:
        self.read_at_start = slot.to_dict()
        if self.pushed:
            self.last_push_at_start = self.pushed[-1]
        self.started.set()
        if self.hold:
            await self.release.wait()


def _record_pushes(state, slot) -> list:
    """``(running, background_queued)`` of the slot's row as each slots push serializes it."""
    pushed: list = []

    def _record(*_args, **_kwargs) -> None:
        row = slot.to_dict()
        pushed.append((row.get("running"), row.get("background_queued")))

    state.push_slots_update.side_effect = _record
    return pushed


def _no_push_reads_started_after_the_wait(pushed: list) -> bool:
    """After the wait's first push, no push reads a turn that runs: ``(True, False)``."""
    waited = pushed[pushed.index((True, True)) :]
    return (True, False) not in waited


def _never_started(slot) -> bool:
    return any("never started" in str(m.get("content")) for m in slot.messages)


async def _ended(task: asyncio.Future, what: str) -> None:
    """Wait for *task*, which an abandoned or cancelled wait ends with an error."""
    await await_until(asyncio.gather(task, return_exceptions=True), what=what)


def _patched_send(runner: _Runner):
    return (
        patch(_GRANT_CHECK, return_value=True),
        patch("kiro_crew.dashboard.chat_handlers._run_chat", new=runner),
        patch("kiro_crew.dashboard.chat_handlers._maybe_auto_title", new=AsyncMock()),
    )


@contextlib.asynccontextmanager
async def _the_only_permit_held(state) -> AsyncIterator[asyncio.Event]:
    """The cap at 1, held by an unattended turn on ``w1`` until the yielded event is set."""
    state.effective_max_background_turns = lambda: 1  # type: ignore[method-assign]
    holder = state.get_or_create_slot("w1", app="crew-keyboard")
    holding, release = asyncio.Event(), asyncio.Event()

    async def _hold() -> None:
        holding.set()
        await release.wait()

    held = asyncio.ensure_future(state.run_background_turn(holder, _hold()))
    try:
        await await_until(holding, what="the turn holding the only permit")
        yield release
    finally:
        release.set()
        await _ended(held, "the permit holder")


@pytest.mark.asyncio
async def test_a_send_waiting_for_a_permit_reads_background_queued_until_it_starts(state) -> None:
    slot = state.get_or_create_slot("s1", app="crew-keyboard")
    pushed = _record_pushes(state, slot)
    runner = _Runner(pushed)
    grant, run_chat, title = _patched_send(runner)
    async with _the_only_permit_held(state) as release:
        with grant, run_chat, title:
            async with _Clients(state) as client:
                await client.send()
                await async_wait_until(
                    lambda: state.background_turn_stats()["waiting"] == 1,
                    describe=state.background_turn_stats,
                )
                detail, row = await client.flags(slot.key)
                # Still the accepted, in-flight turn; not started, and not in fair admission.
                assert (detail["running"], detail["admission_queued"]) == (True, False)
                assert detail.get("background_queued") is True
                assert (row["running"], row["admission_queued"]) == (True, False)
                assert row.get("background_queued") is True
                # The wait's start pushed the slot list with the flag set.
                assert (True, True) in pushed
                holder = state.get_slot("w1")
                assert holder is not None and holder.to_dict().get("background_queued") is False

                release.set()
                await await_until(runner.started, what="the queued turn's start")
                assert runner.read_at_start is not None
                assert runner.read_at_start.get("background_queued") is False
                # The permit pushed the slot list with the flag clear, before the turn ran.
                assert runner.last_push_at_start == (True, False)
                assert slot.task is not None
                await _ended(slot.task, "the queued turn's end")
                detail, row = await client.flags(slot.key)
                assert detail.get("background_queued") is False
                assert row.get("background_queued") is False


@pytest.mark.asyncio
async def test_a_send_that_never_gets_a_permit_stops_reading_background_queued(state) -> None:
    state._BACKGROUND_QUEUE_WAIT_SECS = 0.05  # type: ignore[misc]
    slot = state.get_or_create_slot("s1", app="crew-keyboard")
    pushed = _record_pushes(state, slot)
    runner = _Runner(pushed)
    grant, run_chat, title = _patched_send(runner)
    async with _the_only_permit_held(state):
        with grant, run_chat, title:
            async with _Clients(state) as client:
                await client.send()
                # The outcome, not the task: the 0.05 s wait may end before the send returns.
                await async_wait_until(
                    lambda: _never_started(slot) and not slot.running,
                    describe=lambda: slot.messages,
                )
                detail, row = await client.flags(slot.key)

    assert not runner.started.is_set()
    assert (detail.get("background_queued"), row.get("background_queued")) == (False, False)
    assert (True, True) in pushed and pushed[-1] == (False, False)
    # The frame that ends the wait also ends ``running``: none reads the turn as started.
    assert _no_push_reads_started_after_the_wait(pushed), pushed


@pytest.mark.asyncio
async def test_a_send_cancelled_while_it_waits_stops_reading_background_queued(state) -> None:
    slot = state.get_or_create_slot("s1", app="crew-keyboard")
    pushed = _record_pushes(state, slot)
    runner = _Runner(pushed)
    grant, run_chat, title = _patched_send(runner)
    async with _the_only_permit_held(state):
        with grant, run_chat, title:
            async with _Clients(state) as client:
                await client.send()
                await async_wait_until(
                    lambda: state.background_turn_stats()["waiting"] == 1,
                    describe=state.background_turn_stats,
                )
                assert slot.to_dict().get("background_queued") is True
                task = slot.task
                assert task is not None
                task.cancel()
                await _ended(task, "the cancelled wait")
                detail, _row = await client.flags(slot.key)

    assert not runner.started.is_set()
    assert state.background_turn_stats()["waiting"] == 0
    assert detail.get("background_queued") is False
    assert (True, True) in pushed and pushed[-1] == (False, False)
    # The frame that ends the wait also ends ``running``: none reads the turn as started.
    assert _no_push_reads_started_after_the_wait(pushed), pushed


@pytest.mark.asyncio
async def test_a_turn_with_a_free_permit_never_reads_background_queued(state) -> None:
    state.effective_max_background_turns = lambda: 1  # type: ignore[method-assign]
    slot = state.get_or_create_slot("s1", app="crew-keyboard")
    pushed = _record_pushes(state, slot)
    runner = _Runner(hold=True)
    grant, run_chat, title = _patched_send(runner)
    with grant, run_chat, title:
        async with _Clients(state) as client:
            await client.send()
            await await_until(runner.started, what="the turn's start")
            detail, row = await client.flags(slot.key)
            runner.release.set()
            assert slot.task is not None
            await _ended(slot.task, "the turn's end")

    assert runner.read_at_start is not None
    assert runner.read_at_start.get("background_queued") is False
    assert (detail["running"], detail.get("background_queued")) == (True, False)
    assert (row["running"], row.get("background_queued")) == (True, False)
    assert all(queued is not True for _running, queued in pushed)


@pytest.mark.asyncio
async def test_two_waits_on_one_slot_keep_the_flag_until_both_end(state) -> None:
    slot = state.get_or_create_slot("s1", app="crew-keyboard")
    async with _the_only_permit_held(state):
        first = asyncio.ensure_future(state.run_background_turn(slot, asyncio.sleep(0)))
        second = asyncio.ensure_future(state.run_background_turn(slot, asyncio.sleep(0)))
        await async_wait_until(
            lambda: state.background_turn_stats()["waiting"] == 2,
            describe=state.background_turn_stats,
        )
        first.cancel()
        await _ended(first, "the first wait")
        assert slot.to_dict().get("background_queued") is True
        second.cancel()
        await _ended(second, "the second wait")
        assert slot.to_dict().get("background_queued") is False


@pytest.mark.asyncio
async def test_a_failing_slot_list_push_keeps_the_permit(state) -> None:
    slot = state.get_or_create_slot("s1", app="crew-keyboard")
    ran = asyncio.Event()

    async def _turn() -> None:
        ran.set()

    async with _the_only_permit_held(state) as release:
        state.push_slots_update.side_effect = TypeError("a row that does not serialize")
        waiting = asyncio.ensure_future(state.run_background_turn(slot, _turn()))
        await async_wait_until(
            lambda: state.background_turn_stats()["waiting"] == 1,
            describe=state.background_turn_stats,
        )
        assert slot.to_dict().get("background_queued") is True
        release.set()
        await await_until(waiting, what="the queued turn")

    assert ran.is_set()
    assert slot.to_dict().get("background_queued") is False
    assert state.background_turn_stats() == {"cap": 1, "running": 0, "waiting": 0}
    # The permit came back: the next unattended turn takes it without waiting.
    nxt = asyncio.ensure_future(state.run_background_turn(slot, asyncio.sleep(0)))
    await await_until(nxt, what="the next turn")
