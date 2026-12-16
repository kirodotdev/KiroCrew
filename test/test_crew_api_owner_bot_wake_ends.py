# SPDX-License-Identifier: Apache-2.0
"""Every ref a ``POST /v1/crew/owner/bots/{slug}/wake`` answered 202 for ends once.

The flush that runs a waiting ref reads off the loop at four places: the Bot roster, the
chat's language, the lines of a waiting worker report and an app's grants. Each test holds
one read open, changes the chat while it waits (left open, closing, a close refused, closed
and opened again) or the Bot (deleted, its approval mode cleared), lets the read go, and
checks the one ``bot.turn.completed`` the ref ends with: never none, never two, and never
``cancelled`` for a chat that is still open.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from typing import Any, Callable

import pytest
import test_crew_api_owner_bot_wake as wake_tests
from test_crew_api_owner_bot_wake import _hermetic_home  # noqa: F401 -- autouse fixture
from test_crew_api_owner_bot_wake import BOT, _edit_config, _ends

from kiro_crew.dashboard import app_bot_wake
from kiro_crew.dashboard import crew_api_owner_bot_wake as owner_wake
from kiro_crew.dashboard import mate_thread_wakes, mate_welcome
from kiro_crew.dashboard.chat_api import slot_lifecycle
from kiro_crew.dashboard.chat_handlers import SlotCloseError
from kiro_crew.dashboard.crew_api_event_records import Resync
from kiro_crew.testing.wait import async_wait_until

#: The data home, the route and a recorded dispatch, as the wake's own tests use them.
world = wake_tests.world

#: The reads, by the function the flush hands to a worker thread.
READS = ["roster", "language", "report", "grants"]


class Held:
    """One read of the flush, held open on its worker thread until :meth:`go`."""

    def __init__(self) -> None:
        self.armed = False
        self.entered = threading.Event()
        self.gate = threading.Event()

    def wrap(self, real: Callable[..., Any]) -> Callable[..., Any]:
        def read(*args: Any, **kwargs: Any) -> Any:
            if self.armed and not self.entered.is_set():
                self.entered.set()
                assert self.gate.wait(10), "the test never let the read go"
            return real(*args, **kwargs)

        return read

    async def reached(self) -> None:
        await async_wait_until(self.entered.is_set)

    def go(self) -> None:
        self.gate.set()


def _hold(world: Any, monkeypatch: Any, read: str) -> Held:
    held = Held()
    if read == "roster":
        monkeypatch.setattr(owner_wake, "_still_wakeable", held.wrap(owner_wake._still_wakeable))
    elif read == "language":
        monkeypatch.setattr(
            mate_welcome, "hidden_turn_language", held.wrap(mate_welcome.hidden_turn_language)
        )
    elif read == "report":
        monkeypatch.setattr(mate_thread_wakes, "page_line", held.wrap(lambda _slug: ""))
    else:
        monkeypatch.setattr(app_bot_wake, "still_granted", held.wrap(lambda _slug, apps: apps))
    return held


async def _queue_behind_a_turn(world: Any, read: str) -> None:
    """A ref waits behind a running turn; what the read needs to happen is set up."""
    await world.open()
    world.busy()
    assert (await world.wake())[1]["status"] == "queued"
    await world.held_back()
    if read in ("report", "language"):
        # Only a turn with lines of its own reads the language and the report lines.
        mate_thread_wakes._record_report(world.state, world.key, "worker-1", "Worker", "done")
    elif read == "grants":
        # The app's ref has waited longer, so its turn goes first.
        held = mate_thread_wakes.app_wakes(world.state)[world.key]
        owners = list(held.items())
        held.clear()
        held["chatter"] = ["x"]
        held.update(owners)


async def _run_to_the_end(world: Any) -> None:
    """End every turn the flush starts until no ref waits or runs, and nothing else."""
    wakes = owner_wake.wakes_of(world.state)
    for _ in range(6):
        await async_wait_until(
            lambda: not world.flush_runs or (world.slot is not None and world.slot.running)
        )
        slot = world.slot
        if not (world.waiting or wakes.running) or (
            not world.waiting and not (slot is not None and slot.running)
        ):
            break  # what is left is the end being written
        # Nothing but a turn's end moves the flush on here: a ref left with no flush to
        # run it fails the wait below.
        assert slot is not None and slot.running, "a ref waits and nothing will run it"
        world.end()
        # The turn-end tail, which looks at what waits in the chat.
        mate_thread_wakes.note_turn_end(world.state, slot, "done")
    await world.over()


async def _start(world: Any, monkeypatch: Any, read: str) -> Held:
    """Queue the ref, arm the read and end the running turn: the flush reaches the read.

    The read is replaced first: a flush that already runs holds the names it imported."""
    held = _hold(world, monkeypatch, read)
    await _queue_behind_a_turn(world, read)
    held.armed = True
    world.end()
    await held.reached()
    return held


def _close(world: Any) -> None:
    """The close's last step: the chat leaves the table and what waits for it ends."""
    slot = world.slot
    world.state._slots.pop(world.key)
    owner_wake.chat_closed(world.state, world.key)
    if isinstance(slot.task, asyncio.Future) and not slot.task.done():
        slot.task.cancel()


# ── the chat, while a read waits ─────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("read", READS)
async def test_an_open_chat_runs_the_ref(world, monkeypatch, read) -> None:
    held = await _start(world, monkeypatch, read)
    held.go()
    await _run_to_the_end(world)
    assert _ends() == [("a", "completed")]


@pytest.mark.asyncio
@pytest.mark.parametrize("read", READS)
async def test_a_chat_that_closes_ends_the_ref_cancelled(world, monkeypatch, read) -> None:
    held = await _start(world, monkeypatch, read)
    world.slot.begin_close()
    held.go()
    await async_wait_until(lambda: not world.flush_runs or world.slot.running)
    if world.slot.running:
        world.end()  # the report's or the app's turn, started before the close began
    _close(world)
    await world.over()
    assert _ends() == [("a", "cancelled")]


@pytest.mark.asyncio
@pytest.mark.parametrize("read", READS)
async def test_a_refused_close_still_runs_the_ref(world, monkeypatch, read) -> None:
    held = await _start(world, monkeypatch, read)
    slot = world.slot
    slot.begin_close()
    held.go()
    await async_wait_until(lambda: not world.flush_runs or slot.running)
    if slot.running:
        world.end()  # the report's or the app's turn, started before the close began
        await async_wait_until(lambda: not world.flush_runs)
    # Nothing ended it, and a look is set for when the close is over.
    assert _ends() == [] and owner_wake.wakes_of(world.state).look is not None
    slot.cancel_close()
    owner_wake.recheck(world.state)  # what that look calls
    await _run_to_the_end(world)
    assert _ends() == [("a", "completed")]


@pytest.mark.asyncio
@pytest.mark.parametrize("read", READS)
async def test_a_chat_closed_and_opened_again_ends_the_old_ref_and_runs_the_new(
    world, monkeypatch, read
) -> None:
    """The flush reading for the old chat is the one a new wake finds running."""
    held = await _start(world, monkeypatch, read)
    _close(world)
    await world.open()
    assert (await world.wake("b"))[0] == 202
    held.go()
    await _run_to_the_end(world)
    assert sorted(_ends()) == [("a", "cancelled"), ("b", "completed")]


# ── the Bot, while a read waits ──────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("read", READS)
@pytest.mark.parametrize("change", ["deleted", "approval-mode-cleared"])
async def test_a_bot_that_changes_ends_the_ref_once(world, monkeypatch, read, change) -> None:
    held = await _start(world, monkeypatch, read)
    if change == "deleted":
        _edit_config(lambda agents: agents.pop(BOT))
    else:
        _edit_config(lambda agents: agents[BOT].update(approval_mode=""))
    held.go()
    owner_wake.recheck(world.state)
    await _run_to_the_end(world)
    ends = _ends()
    # Whether it ran first depends on where the read was; it ends once either way.
    assert [ref for ref, _ in ends] == ["a"], ends


# ── the close's own refusals ─────────────────────────────────────────────────


def _refuse(_: Any = None) -> None:
    raise SlotCloseError("refused at the last check", code="refused", status=409)


@pytest.mark.asyncio
async def test_a_close_that_is_refused_leaves_the_ref_waiting(world) -> None:
    """The close's last check refuses it; its caller releases the fence, as close_slot does."""
    await world.open()
    world.busy()
    assert (await world.wake())[1]["status"] == "queued"
    await world.held_back()
    slot = world.slot
    with pytest.raises(SlotCloseError):
        await slot_lifecycle._close_slot(world.state, slot, world.key, pre_pop_check=_refuse)
    slot.cancel_close()
    assert world.slot is slot and not slot.is_closing and _ends() == []
    await _run_to_the_end(world)
    assert _ends() == [("a", "completed")]


@pytest.mark.asyncio
async def test_a_close_that_goes_through_ends_the_ref_cancelled(world) -> None:
    await world.open()
    world.busy()
    assert (await world.wake())[1]["status"] == "queued"
    await world.held_back()
    slot = world.slot
    await slot_lifecycle._close_slot(world.state, slot, world.key)
    await world.over()
    assert world.slot is None and _ends() == [("a", "cancelled")]


# ── a close whose archive save fails ─────────────────────────────────────────


async def _save_fails(*_args: Any, **_kwargs: Any) -> bool:
    raise OSError("the disk is full")


async def _close_through(world: Any, monkeypatch: Any, path: str) -> None:
    """Close the chat along *path* with the archive save failing: the chat is put back."""
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from test_crew_api_grant_turn import _identity

    from kiro_crew.dashboard import chat_handlers

    monkeypatch.setattr(chat_handlers, "save_slot_off_loop", _save_fails)
    slot = world.slot
    if path == "close":
        try:
            with contextlib.suppress(Exception):
                await slot_lifecycle._close_slot(world.state, slot, world.key)
        finally:
            # What close_slot does around it: a chat left in the table drops its fence.
            if world.slot is slot:
                slot.cancel_close()
        return
    monkeypatch.setattr(
        chat_handlers, "select_idle_slot_keys", lambda *_a, **_k: ([world.key], False)
    )
    # The stub selects a tab with fresh rows, and Clean up reads activity again at the pop.
    monkeypatch.setattr("kiro_crew.dashboard.slot_retention.slot_last_activity", lambda _slot: 1.0)
    app = web.Application(middlewares=[_identity])
    app["state"] = world.state
    app.router.add_post("/api/chat/slots/cleanup", chat_handlers.api_chat_slots_cleanup)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat/slots/cleanup", json={}, headers=wake_tests.AS_OWNER)
        assert resp.status == 200, await resp.text()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["close", "archive-pass"])
async def test_a_close_whose_save_fails_ends_the_ref_cancelled_once(
    world, monkeypatch, path
) -> None:
    """The chat was torn down before the save: the ref never runs, and ends once."""
    await world.open()
    world.busy()
    assert (await world.wake())[1]["status"] == "queued"
    await world.held_back()
    slot = world.slot
    await _close_through(world, monkeypatch, path)
    assert world.slot is slot  # put back
    await world.over()
    assert _ends() == [("a", "cancelled")] and world.waiting == []
    if slot.running:
        world.end()
    mate_thread_wakes.note_turn_end(world.state, slot, "done")
    await async_wait_until(lambda: not world.flush_runs)
    # It never ran, and no second end came.
    assert world.turns == [] and _ends() == [("a", "cancelled")]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["close", "archive-pass"])
async def test_a_wake_sent_again_to_the_restored_chat_runs(world, monkeypatch, path) -> None:
    await world.open()
    world.busy()
    assert (await world.wake())[1]["status"] == "queued"
    await world.held_back()
    await _close_through(world, monkeypatch, path)
    await world.over()
    if world.slot.running:
        world.end()
    status, body, _ = await world.wake("b")
    assert status == 202, body
    await _run_to_the_end(world)
    assert _ends() == [("a", "cancelled"), ("b", "completed")]
    assert len(world.turns) == 1 and "#b." in world.turns[0]["prompt"]


# ── a close whose turn outlives it ───────────────────────────────────────────


async def _waiting_on_a_turn(world: Any) -> Any:
    """A ref waits behind a running turn, and the flush waits for that turn to end."""
    await world.open()
    world.busy()
    assert (await world.wake())[1]["status"] == "queued"
    await world.held_back()
    assert world.flush_runs
    return world.slot


def _close_leaving_the_turn(world: Any) -> None:
    """The close's pop and end, with a turn that outlives its wait and never ends."""
    world.state._slots.pop(world.key)
    owner_wake.chat_closed(world.state, world.key)


def _owe(world: Any, what: str) -> None:
    """Something other than a wake waits for the chat's flush, and asks for it."""
    if what == "report":
        mate_thread_wakes._record_report(world.state, world.key, "worker-1", "Worker", "done")
    elif what == "notice":
        mate_thread_wakes._kept_notices(world.state)[world.key] = "a kept notice"
    else:
        mate_thread_wakes._user_actions(world.state)[world.key] = ["the owner picked A"]
    mate_thread_wakes.schedule_flush(world.state, world.key)


@pytest.mark.asyncio
async def test_a_wake_to_a_chat_reopened_while_the_old_turn_runs_starts_at_once(world) -> None:
    old = await _waiting_on_a_turn(world)
    _close_leaving_the_turn(world)
    await world.open()
    assert (await world.wake("b"))[0] == 202
    await world.started()
    assert world.slot is not old and "#b." in world.turns[0]["prompt"]
    await _run_to_the_end(world)
    assert _ends() == [("a", "cancelled"), ("b", "completed")] and not old.task.done()


@pytest.mark.asyncio
@pytest.mark.parametrize("what", ["report", "notice", "user-action"])
async def test_what_a_reopened_chat_is_owed_runs_while_the_old_turn_runs(world, what) -> None:
    await _waiting_on_a_turn(world)
    _close_leaving_the_turn(world)
    await world.open()
    _owe(world, what)
    await world.started()
    await world.over()
    assert _ends() == [("a", "cancelled")]


@pytest.mark.asyncio
async def test_two_wakes_to_a_reopened_chat_share_one_flush(world) -> None:
    await _waiting_on_a_turn(world)
    _close_leaving_the_turn(world)
    await world.open()
    world.busy()  # the reopened chat is busy, so both wakes wait for its turn
    assert [(await world.wake(ref))[1]["status"] for ref in ("b", "c")] == ["queued"] * 2
    first = mate_thread_wakes._tasks(world.state)[world.key]
    await world.held_back()
    assert mate_thread_wakes._tasks(world.state)[world.key] is first and not first.done()
    await _run_to_the_end(world)
    assert _ends() == [("a", "cancelled"), ("b", "completed"), ("c", "completed")]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["close", "archive-pass"])
async def test_a_restored_chat_gets_the_report_that_waited(world, monkeypatch, path) -> None:
    """A failed save puts the same chat back: the flush that waited on its turn goes on."""
    slot = await _waiting_on_a_turn(world)
    mate_thread_wakes._record_report(world.state, world.key, "worker-1", "Worker", "done")
    await _close_through(world, monkeypatch, path)
    assert world.slot is slot
    await world.over()
    if slot.task is not None and not slot.task.done():
        world.end()
    else:
        slot.task = None
    mate_thread_wakes.note_turn_end(world.state, slot, "done")
    await world.started()
    assert _ends() == [("a", "cancelled")]
    status, body, _ = await world.wake("b")
    assert status == 202, body
    await _run_to_the_end(world)
    assert _ends() == [("a", "cancelled"), ("b", "completed")]


# ── an old chat's turn beside the reopened chat's ────────────────────────────

#: What the old turn reports.
OUTCOMES = {"success": "completed", "fail": "failed", "stopped": "cancelled"}
REOPENS = ["not-reopened", "reopened", "reopened-and-woken"]


def _tail_task(world: Any, monkeypatch: Any) -> tuple[asyncio.Event, list[Any]]:
    """Give the next turn a task that, once cancelled, stays in its tail until released and
    then runs what the test put in the list."""
    release, tail = asyncio.Event(), []

    async def turn() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release.wait()
            tail[0]()

    def busy(slot: Any = None) -> None:
        slot.task = asyncio.create_task(turn())
        monkeypatch.delattr(world, "busy")

    monkeypatch.setattr(world, "busy", busy, raising=False)
    return release, tail


async def _old_turn(world: Any) -> Any:
    """A wake ``a`` whose turn holds its chat."""
    await world.open()
    assert (await world.wake())[0] == 202
    await world.started()
    return world.slot


async def _reopen(world: Any, how: str) -> None:
    if how == "not-reopened":
        return
    await world.open()
    if how == "reopened-and-woken":
        assert (await world.wake("b"))[0] == 202
        await async_wait_until(lambda: world.slot.running)


def _report(world: Any, slot: Any, outcome: str, turn_id: str = "first") -> None:
    if outcome == "stopped":
        slot._stop_generation += 1
    owner_wake.note_turn_end(world.state, slot, OUTCOMES[outcome], actor="gateway", turn_id=turn_id)


async def _finish_the_new(world: Any, how: str) -> None:
    if how == "reopened-and-woken":
        world.end()
    await world.over()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", OUTCOMES)
@pytest.mark.parametrize("how", REOPENS)
@pytest.mark.parametrize(
    "old_turn", ["running", "in-its-tail", "continuation-queued", "never-ends"]
)
async def test_an_old_turn_ends_with_its_own_result(
    world, monkeypatch, old_turn, how, outcome
) -> None:
    if old_turn == "in-its-tail":
        release, tail = _tail_task(world, monkeypatch)
    old = await _old_turn(world)
    task = old.task
    expected = OUTCOMES[outcome]
    if old_turn == "continuation-queued":
        world.continue_after(OUTCOMES[outcome])
        # A failed turn is not run again, so its wake ended before the close; any other
        # waited for a continuation that the close keeps from running.
        expected = "failed" if outcome == "fail" else "cancelled"
    if old_turn == "in-its-tail":
        # The real close: the chat leaves the table, then waits for the task, whose tail
        # reports the turn after the new wake landed.
        tail.append(lambda: _report(world, old, outcome))
        closing = asyncio.create_task(slot_lifecycle._close_slot(world.state, old, world.key))
        await async_wait_until(lambda: world.slot is None)
        await _reopen(world, how)
        release.set()
        await closing
    else:
        _close_leaving_the_turn(world)
        await _reopen(world, how)
        if old_turn != "continuation-queued":
            _report(world, old, outcome)
        if old_turn != "never-ends":
            task.set_result(None)
    await _finish_the_new(world, how)
    new = [("b", "completed")] if how == "reopened-and-woken" else []
    assert sorted(_ends()) == [("a", expected), *new]


@pytest.mark.asyncio
async def test_a_turn_that_never_reports_has_no_end_until_the_gateway_stops(world) -> None:
    """Its entry stays, the new wake ends on its own, and the stream is marked lost."""
    old = await _old_turn(world)
    _close_leaving_the_turn(world)
    await _reopen(world, "reopened-and-woken")
    world.end()
    wakes = owner_wake.wakes_of(world.state)
    await async_wait_until(lambda: not wakes.ending)
    assert _ends() == [("b", "completed")] and [r.slot for r in wakes.running] == [old]


async def _two_old_turns(world: Any) -> list[Any]:
    """Wakes ``a`` and ``b``, each left running by a close, and ``c`` in the third chat."""
    slots = [await _old_turn(world)]
    for ref in ("b", "c"):
        _close_leaving_the_turn(world)
        await world.open()
        assert (await world.wake(ref))[0] == 202
        await async_wait_until(lambda: world.slot.running)
        slots.append(world.slot)
    return slots


@pytest.mark.asyncio
async def test_two_old_turns_and_the_new_one_each_end_once(world) -> None:
    first, second, _ = await _two_old_turns(world)
    for old, result in ((second, "fail"), (first, "success")):
        _report(world, old, result)
        old.task.set_result(None)
    world.end()
    await world.over()
    assert sorted(_ends()) == [("a", "completed"), ("b", "failed"), ("c", "completed")]


@pytest.mark.asyncio
async def test_a_stop_of_the_gateway_loses_the_stream_with_old_turns_unended(world) -> None:
    await _two_old_turns(world)
    await owner_wake.lose_owner_wakes(world.client.server.app)
    with pytest.raises(Resync):
        _ends()
