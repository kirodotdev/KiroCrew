"""``POST /v1/crew/chats/{chat_id}/cancel``: stop one chat's running turn by its id.

The harness of ``test_crew_api_chat_send``: a real dashboard state, chat list, turn runner
and stop. The engine is a double, and so is the session manager's ``stop_turn``, which ends
the engine's turn as an acknowledged cancel does.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
import yaml
from aiohttp.test_utils import TestClient, TestServer
from jsonschema import Draft202012Validator
from session_helpers import (  # noqa: F401 -- the fixture is requested by name
    _mock_provider_factory,
    cfg_fixture,
)
from test_crew_api_chat_send import _SPEC, _app, _Crew
from test_crew_api_chat_send_busy import _events

from kiro_crew.acp.client import AcpError
from kiro_crew.acp.types import EVENT_COMPLETE
from kiro_crew.cron import CronPauseNotSaved
from kiro_crew.dashboard import chat_handlers, chat_runner, crew_api_auth
from kiro_crew.dashboard import crew_api_chat_cancel as cancel
from kiro_crew.dashboard import crew_api_chat_stream as stream
from kiro_crew.dashboard import crew_api_chat_stream_route as stream_route
from kiro_crew.dashboard import mate_thread_wakes, route_access, stop_report_hold
from kiro_crew.dashboard.chat_api import turn_stop
from kiro_crew.dashboard.crew_api_chat_names import CANCEL_PATH
from kiro_crew.session import SessionManager
from kiro_crew.testing.wait import async_wait_until

OTHER = "resp_" + "0" * 32


class _Stops:
    """``sessions.stop_turn``: each call, and what it answers."""

    def __init__(self, crew: _Crew) -> None:
        self.crew = crew
        self.calls: list[dict[str, Any]] = []
        self.outcome = "acked"
        #: Cleared, the acknowledgement does not come yet.
        self.ack = asyncio.Event()
        self.ack.set()

    async def __call__(self, key: str, **kwargs: Any) -> str:
        self.calls.append({"key": key, **kwargs})
        if not kwargs["force"]:
            await self.ack.wait()
        if self.outcome == "acked":
            self.crew.engine.stop_reason = "cancelled"
            self.crew.engine.go.set()
            if (on_soft := kwargs.get("on_soft")) is not None:
                await on_soft()
        return self.outcome


@pytest_asyncio.fixture
async def crew(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    crew = _Crew(tmp_path)
    crew.stops = crew.state.sessions.stop_turn = _Stops(crew)
    crew.state.sessions.is_compacting = lambda _key: False
    app = _app(crew)
    app.router.add_post(CANCEL_PATH, cancel.api_chat_turn_cancel)
    app.router.add_post("/api/chat/slots/{slot}/stop", chat_handlers.api_chat_slot_stop)
    async with TestClient(TestServer(app)) as client:
        crew.http = client
        try:
            yield crew
        finally:
            crew.stops.ack.set()
            await crew.settle(*crew.state._slots.values())


async def _within(awaitable: Any) -> Any:
    """Await what only this test can release, so that a hang fails it here."""
    return await asyncio.wait_for(awaitable, timeout=30)


async def _post(
    crew: Any, chat: str, body: Any, status: int, headers: dict[str, str] | None = None
) -> dict[str, Any]:
    raw = body if isinstance(body, str) else json.dumps(body)
    given = {"Content-Type": "application/json", **(headers or {})}
    resp = await _within(
        crew.http.post(CANCEL_PATH.replace("{chat_id}", chat), data=raw, headers=given)
    )
    answer = await resp.json()
    assert resp.status == status, answer
    if status == 409:
        assert int(resp.headers["Retry-After"]) > 0
    return answer


async def _next_turn(crew: Any, slot: Any) -> Any:
    """End the running turn and start another."""
    await crew.settle(slot)
    crew.engine.prompts.clear()
    return await crew.running(slot)


def _cards(slot: Any) -> int:
    return sum(1 for m in slot.messages if '"stop_event"' in str(m.get("cls")))


# ── what is stopped ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_named_turn_is_stopped_as_the_dashboards_stop_does(crew) -> None:
    slot, chat = crew.chat()
    record = await crew.running(slot)
    answer = await _post(crew, chat, {"response_id": record.response_id}, 200)
    assert answer == {
        "object": "chat.cancel",
        "chat": chat,
        "response_id": record.response_id,
        "status": "cancelling",
    }
    [call] = crew.stops.calls
    assert (call["key"], call["force"], call["preserve_queue"]) == ("dashboard:c1", False, True)
    assert _cards(slot) == 1
    await async_wait_until(lambda: record.result is not None)


@pytest.mark.asyncio
async def test_another_turns_id_stops_nothing(crew) -> None:
    slot, chat = crew.chat()
    first = await crew.running(slot)
    record = await _next_turn(crew, slot)
    for stale in (first.response_id, OTHER):
        refused = await _post(crew, chat, {"response_id": stale}, 410)
        assert refused["error"]["code"] == "response_ended"
    assert crew.stops.calls == [] and _cards(slot) == 0
    assert record.result is None and slot.running


@pytest.mark.asyncio
async def test_a_turn_that_opens_during_the_call_is_not_stopped(crew, monkeypatch) -> None:
    slot, chat = crew.chat()
    first = await crew.running(slot)
    real = turn_stop._may_cancel_cron_run

    async def _turn_changes(*args: Any) -> bool:
        # The last await before the ids are compared.
        await _next_turn(crew, slot)
        return await real(*args)

    monkeypatch.setattr(chat_handlers, "_may_cancel_cron_run", _turn_changes)
    refused = await _post(crew, chat, {"response_id": first.response_id}, 410)
    assert refused["error"]["code"] == "response_ended"
    assert crew.stops.calls == [] and slot.running


@pytest.mark.asyncio
async def test_a_chat_with_no_running_turn_is_410_and_holds_nothing(crew) -> None:
    slot, chat = crew.chat()
    record = await crew.running(slot)
    await crew.settle(slot)
    for ended in (record.response_id, OTHER):
        refused = await _post(crew, chat, {"response_id": ended}, 410)
        assert refused["error"]["code"] == "response_ended"
    assert crew.stops.calls == [] and _cards(slot) == 0
    assert not stop_report_hold.holds(slot)


# ── the state table: this route beside Stop in the dashboard ─────────────────


async def _stop(crew: Any, who: str, slot: Any, record: Any) -> None:
    if who == "api":
        await _post(crew, crew.id_of(slot), {"response_id": record.response_id}, 200)
        return
    resp = await _within(crew.http.post(f"/api/chat/slots/{slot.key}/stop"))
    assert resp.status == 200 and (await resp.json())["ok"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["api", "dashboard"])
@pytest.mark.parametrize("waits_on", ["nothing", "approval", "question"])
@pytest.mark.parametrize("kind", ["chat", "bot"])
async def test_a_stopped_turn_ends_cancelled_and_the_queue_runs_next(
    crew, monkeypatch, kind, waits_on, who
) -> None:
    slot = crew.bots_chat(monkeypatch) if kind == "bot" else crew.chat()[0]
    record = await crew.running(slot)
    approval = question = None
    if waits_on == "approval":
        approval = slot._approval_futures["r1"] = asyncio.get_running_loop().create_future()
    elif waits_on == "question":
        question = asyncio.get_running_loop().create_future()
        crew.state._question_futures["q1"] = question
        crew.state._pending_questions["q1"] = {"slot": slot.key}
    slot.queue_append("next")
    reader = asyncio.ensure_future(_events(crew.http, crew.id_of(slot)))
    book = stream.book(crew.state)
    await async_wait_until(lambda: book.readers == 1)

    await _stop(crew, who, slot, record)

    events = await _within(reader)
    assert events[-1]["type"] == "response.incomplete"
    ended = events[-1]["response"]
    assert (ended["id"], ended["status"]) == (record.response_id, "cancelled")
    assert record.result == "cancelled"
    if approval is not None:
        assert approval.result() == "rejected"
    if question is not None:
        assert question.result() is None
    await crew.settle(slot)
    assert sum("next" in prompt for prompt in crew.engine.prompts) == 1
    [call] = crew.stops.calls
    assert call["preserve_queue"] is True and call["force"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["api", "dashboard"])
@pytest.mark.parametrize("kind", ["chat", "bot"])
async def test_a_stop_holds_the_sub_agents_reports_and_a_bots_next_wake(
    crew, monkeypatch, kind, who
) -> None:
    slot = crew.bots_chat(monkeypatch) if kind == "bot" else crew.chat()[0]
    record = await crew.running(slot)
    monkeypatch.setattr(mate_thread_wakes, "is_crewmate_thread", lambda _slot: kind == "bot")
    await _stop(crew, who, slot, record)
    await async_wait_until(lambda: not slot.running)
    assert stop_report_hold.holds(slot)
    assert mate_thread_wakes.stop_held(crew.state, slot.key) is (kind == "bot")


@pytest.mark.asyncio
async def test_a_waiting_message_is_not_a_turn_and_stays_when_its_forerunner_stops(crew) -> None:
    slot, chat = crew.chat()
    record = await crew.running(slot)
    waiting = await crew.post(chat, {"text": "next"})
    assert (waiting["status"], waiting["response_id"]) == ("queued", None)
    crew.engine.held = asyncio.Event()
    try:
        await _post(crew, chat, {"response_id": record.response_id}, 200)
        await async_wait_until(lambda: "next" in crew.engine.prompts[-1])
        # The next turn runs: the first one's id does not reach it.
        refused = await _post(crew, chat, {"response_id": record.response_id}, 410)
        assert refused["error"]["code"] == "response_ended"
        following = stream.running(crew.state, slot.key)
        assert following is not None and following.result is None and slot.running
        assert following.message_ids == (waiting["id"],) and len(crew.stops.calls) == 1
    finally:
        crew.engine.held.set()


@pytest.mark.asyncio
async def test_a_turn_still_getting_its_session_has_no_id_to_stop(crew) -> None:
    slot, chat = crew.chat()
    acquired = crew.state.sessions.get_or_create.return_value
    asked, free = asyncio.Event(), asyncio.Event()

    async def _acquire(*_args: Any, **_kwargs: Any) -> Any:
        asked.set()
        await free.wait()
        return acquired

    crew.state.sessions.get_or_create = _acquire
    slot.append("user", "typed", "msg msg-u", meta={})
    slot.task = asyncio.ensure_future(
        chat_handlers._run_chat(crew.state, slot, "typed", _directive_user_origin=True)
    )
    await _within(asked.wait())
    assert slot.running and stream.running(crew.state, slot.key) is None
    await _post(crew, chat, {"response_id": OTHER}, 410)
    assert crew.stops.calls == [] and _cards(slot) == 0
    free.set()
    await crew.settle(slot)
    assert "typed" in crew.engine.prompts[-1]


@pytest.mark.asyncio
async def test_a_stop_that_fails_can_be_asked_again(crew, monkeypatch) -> None:
    slot, chat = crew.chat()
    record = await crew.running(slot)

    async def _breaks(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("broken")

    body = {"response_id": record.response_id}
    with monkeypatch.context() as patched:
        patched.setattr(chat_handlers, "stop_slot_turn_for_person", _breaks)
        resp = await _within(crew.http.post(CANCEL_PATH.replace("{chat_id}", chat), json=body))
        assert resp.status >= 500 and not record.stopping
    await _post(crew, chat, body, 200)
    assert len(crew.stops.calls) == 1


@pytest.mark.asyncio
async def test_a_turn_whose_prompt_is_not_out_yet_is_stopped_and_ends_cancelled(
    crew, monkeypatch
) -> None:
    monkeypatch.setattr(
        "kiro_crew.dashboard.turn_dispatch.native_cancel_ack_timeout_secs", lambda: 0.01
    )
    slot, chat = crew.chat()
    crew.engine.go.clear()
    opened = asyncio.Event()

    class _Quiet:
        """An engine that was given no prompt: the provider holds no turn."""

        def __aiter__(self) -> Any:
            return self

        async def __anext__(self) -> Any:
            opened.set()
            await crew.engine.go.wait()
            raise StopAsyncIteration

    client = crew.state.sessions.get_or_create.return_value[0]
    client.stream = lambda _message: _Quiet()
    slot.append("user", "typed", "msg msg-u", meta={})
    slot.task = asyncio.ensure_future(
        chat_handlers._run_chat(crew.state, slot, "typed", _directive_user_origin=True)
    )
    await _within(opened.wait())
    record = stream.running(crew.state, slot.key)
    crew.stops.outcome = "idle"
    await _post(crew, chat, {"response_id": record.response_id}, 200)
    await async_wait_until(lambda: record.result is not None)
    assert record.result == "cancelled"


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["api", "dashboard"])
async def test_a_send_that_waits_for_admission_is_a_later_turn(crew, monkeypatch, who) -> None:
    """The named turn ends while its stop is on the way and a new send waits: only the
    dashboard's Stop, which names no turn, ends that wait."""
    slot, _chat = crew.chat()
    record = await crew.running(slot)
    ended: list[str] = []

    async def _cancel_waiting(slot_key: str) -> bool:
        ended.append(slot_key)
        return True

    monkeypatch.setattr(
        "kiro_crew.shared_crew.admission_entry.cancel_waiting_send", _cancel_waiting
    )
    crew.stops.outcome = "idle"
    crew.stops.ack.clear()
    stopping = asyncio.ensure_future(_stop(crew, who, slot, record))
    await async_wait_until(lambda: crew.stops.calls)
    await crew.settle(slot)
    crew.stops.ack.set()
    await _within(stopping)
    assert record.result == "completed"
    assert ended == ([slot.key] if who == "dashboard" else [])


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["api", "dashboard"])
async def test_a_scheduled_run_is_cancelled_through_the_scheduler(crew, who) -> None:
    """A cron-born tab's run has no task in the chat: the scheduler's own cancel ends it."""
    slot, _chat = crew.chat("cron-j1")
    slot.linked_session_key = "cron:j1"
    slot._linked_session_busy = lambda key: key == "cron:j1"
    asked: list[str] = []

    async def _cancel(job_id: str) -> bool:
        asked.append(job_id)
        return True

    crew.state.crons = SimpleNamespace(cancel=_cancel)
    assert stream.open_run(crew.state, "cron:j1") is not None
    record = stream.running(crew.state, slot.key)
    if who == "api":
        await _post(crew, crew.id_of(slot), {"response_id": OTHER}, 410)
        assert asked == []
    await _stop(crew, who, slot, record)
    assert asked == ["j1"] and crew.stops.calls == []
    stream.close_turn(crew.state, slot.key, record.turn, "cancelled")
    if who == "api":
        await _post(crew, crew.id_of(slot), {"response_id": record.response_id}, 410)
        assert asked == ["j1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("waits", [False, True])
async def test_a_stopped_scheduled_run_leaves_the_message_behind_it(crew, waits) -> None:
    """A message sent during the run waits with a task of its own; a repeat asks nobody."""
    slot, _chat = crew.chat("cron-j1")
    slot.linked_session_key = "cron:j1"
    slot._linked_session_busy = lambda key: key == "cron:j1"
    asked: list[str] = []
    ending = asyncio.Event()

    async def _cancel(job_id: str) -> bool:
        asked.append(job_id)
        await ending.wait()
        return True

    crew.state.crons = SimpleNamespace(cancel=_cancel)
    assert stream.open_run(crew.state, "cron:j1") is not None
    record = stream.running(crew.state, slot.key)
    free = asyncio.Event()
    acquired = crew.state.sessions.get_or_create.return_value
    waiting = asyncio.Event()

    async def _acquire(*_args: Any, **_kwargs: Any) -> Any:
        waiting.set()
        await free.wait()
        return acquired

    if waits:
        crew.stops.outcome = "idle"  # The session's turn is the scheduler's.
        crew.state.sessions.get_or_create = _acquire
        slot.append("user", "later", "msg msg-u", meta={})
        slot.task = asyncio.ensure_future(
            chat_handlers._run_chat(crew.state, slot, "later", _directive_user_origin=True)
        )
        await _within(waiting.wait())
    chat, body = crew.id_of(slot), {"response_id": record.response_id}
    try:
        first = asyncio.ensure_future(_post(crew, chat, body, 200))
        await async_wait_until(lambda: asked or first.done())
        ended = asyncio.ensure_future(_post(crew, chat, body, 200)) if asked else first
        if asked:
            assert (await _within(ended))["status"] == "cancelling"
    finally:
        ending.set()
    assert (await _within(first))["status"] == "cancelling"
    stream.close_turn(crew.state, slot.key, record.turn, "cancelled")
    free.set()
    await async_wait_until(lambda: not slot.running)
    assert any("later" in prompt for prompt in crew.engine.prompts) is waits
    assert asked == ["j1"] and crew.stops.calls == []
    assert slot._stop_state == "idle" and _cards(slot) == 0


@pytest.mark.asyncio
async def test_a_scheduled_run_that_took_no_stop_can_be_asked_again(crew) -> None:
    slot, _chat = crew.chat("cron-j1")
    slot.linked_session_key = "cron:j1"
    slot._linked_session_busy = lambda key: key == "cron:j1"
    answers: list[Any] = [False, CronPauseNotSaved("the pause was not saved")]

    async def _cancel(_job_id: str) -> bool:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    crew.state.crons = SimpleNamespace(cancel=_cancel)
    assert stream.open_run(crew.state, "cron:j1") is not None
    record = stream.running(crew.state, slot.key)
    later = asyncio.Event()
    slot.task = asyncio.ensure_future(later.wait())
    chat, body = crew.id_of(slot), {"response_id": record.response_id}
    refused = await _post(crew, chat, body, 409)
    assert refused["error"]["code"] == "chat_busy"
    # Asked again the scheduler ends the run; only the job's pause was not saved.
    path = CANCEL_PATH.replace("{chat_id}", chat)
    resp = await _within(crew.http.post(path, json=body))
    assert (resp.status, (await resp.json())["error"]["code"]) == (409, "cron_pause_not_saved")
    assert answers == [] and crew.stops.calls == []
    stream.close_turn(crew.state, slot.key, record.turn, "incomplete")
    assert record.result == "cancelled"
    later.set()
    await _within(slot.task)


@pytest.mark.asyncio
async def test_a_turn_that_gave_its_session_back_is_not_stopped(crew, monkeypatch) -> None:
    """The next holder of the session, such as a scheduled run, can already prompt on it."""
    slot, chat = crew.chat()
    record = await crew.running(slot)
    released, finish = asyncio.Event(), asyncio.Event()

    async def _held(*_args: Any, **_kwargs: Any) -> None:
        released.set()
        await finish.wait()

    monkeypatch.setattr(chat_runner, "_report_unclaimed_directives", _held)
    crew.engine.go.set()
    try:
        await async_wait_until(released.is_set)
        assert slot.running and record.result is None
        refused = await _post(crew, chat, {"response_id": record.response_id}, 410)
        assert refused["error"]["code"] == "response_ended"
        assert crew.stops.calls == [] and _cards(slot) == 0
    finally:
        finish.set()
    await crew.settle(slot)
    assert record.result == "completed"


@pytest.mark.asyncio
async def test_a_stopped_turn_that_hangs_reads_as_not_ended_on_its_stream(
    crew, monkeypatch
) -> None:
    """A repeat stops nothing more; only the stream tells that the turn has not ended."""
    slot, chat = crew.chat()
    record = await crew.running(slot)
    hangs, finish = asyncio.Event(), asyncio.Event()

    async def _held(*_args: Any, **_kwargs: Any) -> None:
        hangs.set()
        await finish.wait()

    monkeypatch.setattr(chat_runner, "_report_unclaimed_directives", _held)
    body = {"response_id": record.response_id}
    path = stream_route.PATH.replace("{chat_id}", chat)
    try:
        await _post(crew, chat, body, 200)
        await async_wait_until(hangs.is_set)
        await _post(crew, chat, body, 200)
        assert len(crew.stops.calls) == 1
        async with crew.http.get(path, params=body) as open_:
            assert open_.status == 200
    finally:
        finish.set()
    await crew.settle(slot)
    async with crew.http.get(path, params=body) as ended:
        assert ended.status == 410
    assert record.result == "cancelled"


@pytest.mark.asyncio
async def test_a_turn_that_ended_before_the_chat_is_free_is_not_stopped(crew, monkeypatch) -> None:
    """The turn's end goes out before the hand-off of the queue, which still holds the chat."""
    slot, chat = crew.chat()
    record = await crew.running(slot)
    real, holds, finish = chat_runner._hand_off_queue, asyncio.Event(), asyncio.Event()

    async def _held(*args: Any, **kwargs: Any) -> None:
        holds.set()
        await finish.wait()
        await real(*args, **kwargs)

    monkeypatch.setattr(chat_runner, "_hand_off_queue", _held)
    crew.engine.go.set()
    try:
        await async_wait_until(holds.is_set)
        assert record.result == "completed" and slot.turn_running
        await _post(crew, chat, {"response_id": record.response_id}, 410)
        assert crew.stops.calls == [] and _cards(slot) == 0
    finally:
        finish.set()
    await crew.settle(slot)


@pytest.mark.asyncio
@pytest.mark.parametrize("stopped", [False, True])
async def test_a_turn_whose_session_another_task_took_is_not_stopped(crew, stopped) -> None:
    """A turn that ends by resetting its session: a scheduled run can claim the new one."""
    slot, chat = crew.chat()
    holders: dict[str, Any] = {}
    crew.state.sessions.turn_holder = holders.get
    holders["dashboard:c1"] = mine = object()
    record = await crew.running(slot)
    assert record.holder is mine
    body = {"response_id": record.response_id}
    if stopped:
        crew.stops.outcome = "hard"
        await _post(crew, chat, body, 200)
    before = len(crew.stops.calls)
    for holder in (None, object()):
        holders["dashboard:c1"] = holder
        await _post(crew, chat, body, 200 if stopped else 409)
    assert len(crew.stops.calls) == before and _cards(slot) == before
    crew.engine.go.set()
    await crew.settle(slot)


KEY = "dashboard:c1"


class _Holder:
    """A task that holds the chat's session in the real session manager."""

    def __init__(self, manager: SessionManager) -> None:
        self.manager = manager
        self.has, self.again, self.leave = asyncio.Event(), asyncio.Event(), asyncio.Event()
        self.task = asyncio.ensure_future(self._hold())

    async def _hold(self) -> None:
        await self.manager.get_or_create(KEY)
        self.has.set()
        await self.again.wait()
        if not self.leave.is_set():
            # The turn's own retry: a new session, claimed by the same task.
            await self.manager.reset(KEY)
            await self.manager.get_or_create(KEY)
            self.has.set()
        await self.leave.wait()
        self.manager.release(KEY)

    async def give_back(self) -> None:
        self.leave.set()
        self.again.set()
        await _within(self.task)


@pytest_asyncio.fixture
async def held(crew, cfg):
    """The chat's turn runs, and its task holds a session of the real session manager."""
    manager = SessionManager(cfg, provider_factory=_mock_provider_factory())
    crew.state.sessions.stop_turn = manager.stop_turn
    crew.state.sessions.turn_holder = manager.turn_holder
    mine = _Holder(manager)
    await _within(mine.has.wait())
    slot, chat = crew.chat()
    record = await crew.running(slot)
    assert record.holder is mine.task
    holders = [mine]
    try:
        yield SimpleNamespace(
            manager=manager, mine=mine, slot=slot, chat=chat, record=record, holders=holders
        )
    finally:
        # The suite's own cleanup may have cancelled a holder that still waits.
        for holder in holders:
            holder.task.cancel()
        await asyncio.gather(*(holder.task for holder in holders), return_exceptions=True)
        await manager.close_all(drain_timeout=0)


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["cancel", "abort", "lock"])
async def test_a_turn_that_ends_while_its_stop_is_unanswered_costs_no_one_the_session(
    crew, held, when
) -> None:
    """The next holder, such as a scheduled run, keeps its session and its queue."""
    manager, session = held.manager, held.manager._sessions[KEY]
    entry = ("1.0", "someone else's", {})

    async def _next_holder() -> None:
        crew.engine.go.set()
        await held.mine.give_back()
        held.holders.append(_Holder(manager))
        await _within(held.holders[-1].has.wait())
        session.queue.append(entry)

    async def _unanswered(*, wait_ack_timeout: float) -> str:
        if when == "cancel":
            await _next_holder()
        return "timeout"

    async def _abort(_key: str, _session: Any) -> None:
        if when == "abort":
            await _next_holder()
        elif when == "lock":
            # The turn ends while the reset waits for the session lock.
            await manager._lock.acquire()
            crew.engine.go.set()

            async def _ends() -> None:
                await async_wait_until(lambda: bool(manager._lock._waiters))
                session.turn_owner = asyncio.current_task()
                session.queue.append(entry)
                manager._lock.release()

            held.ends = asyncio.ensure_future(_ends())

    session.provider.cancel = _unanswered
    manager._send_abort_for_session = _abort
    await _post(crew, held.chat, {"response_id": held.record.response_id}, 200)
    assert manager._sessions.get(KEY) is session
    session.provider.shutdown.assert_not_awaited()
    assert list(session.queue) == [entry]
    await crew.settle(held.slot)
    assert held.record.result == "completed"
    session.queue.clear()


@pytest.mark.asyncio
async def test_an_unanswered_stop_restarts_the_session_its_turn_still_holds(crew, held) -> None:
    session = held.manager._sessions[KEY]

    async def _unanswered(*, wait_ack_timeout: float) -> str:
        crew.engine.stop_reason = "cancelled"
        crew.engine.go.set()
        return "timeout"

    session.provider.cancel = _unanswered
    await _post(crew, held.chat, {"response_id": held.record.response_id}, 200)
    session.provider.shutdown.assert_awaited()
    assert held.manager._sessions.get(KEY) is not session
    await async_wait_until(lambda: held.record.result is not None)
    assert held.record.result == "cancelled"


@pytest.mark.asyncio
async def test_a_stop_named_for_another_holder_leaves_no_trace(held) -> None:
    """``stop_turn`` refuses by itself, whatever its caller compared before."""
    manager, session = held.manager, held.manager._sessions[KEY]
    session.queue.append(("1.0", "kept", {}))
    before = manager.stop_generation(KEY)
    assert await manager.stop_turn(KEY, holder=object()) == "idle"
    session.provider.cancel.assert_not_awaited()
    assert manager.stop_generation(KEY) == before and len(session.queue) == 1
    session.queue.clear()


@pytest.mark.asyncio
async def test_a_turn_that_changed_its_session_is_stopped_on_the_new_one(crew, held) -> None:
    """Between the two sessions nobody holds one: busy, and the caller asks again."""
    manager, first = held.manager, held.manager._sessions[KEY]
    body = {"response_id": held.record.response_id}
    held.mine.has.clear()
    await manager.reset(KEY)
    refused = await _post(crew, held.chat, body, 409)
    assert refused["error"]["code"] == "chat_busy"
    held.mine.again.set()
    await _within(held.mine.has.wait())
    second = manager._sessions[KEY]
    assert second is not first

    async def _acked(*, wait_ack_timeout: float) -> str:
        crew.engine.stop_reason = "cancelled"
        crew.engine.go.set()
        return "acked"

    second.provider.cancel = _acked
    await _post(crew, held.chat, body, 200)
    first.provider.cancel.assert_not_awaited()
    await async_wait_until(lambda: held.record.result is not None)
    assert held.record.result == "cancelled"


@pytest.mark.asyncio
async def test_a_gateway_that_closes_stops_nothing_and_keeps_the_queue(crew, held) -> None:
    held.slot.queue_append("next")
    provider = held.manager._sessions[KEY].provider
    await held.manager.close_all(drain_timeout=0)
    refused = await _post(crew, held.chat, {"response_id": held.record.response_id}, 409)
    assert refused["error"]["code"] == "chat_busy"
    provider.cancel.assert_not_awaited()
    assert [entry["content"] for entry in held.slot._queue] == ["next"]
    assert held.record.result is None and _cards(held.slot) == 0
    # The closing gateway cancels the turn's own task: its stream still ends.
    crew.state.sessions.final_drain_started = True
    held.slot._queue.clear()
    held.slot.task.cancel()
    await async_wait_until(lambda: held.record.result is not None)
    assert held.record.result == "incomplete"


@pytest.mark.asyncio
async def test_a_turn_whose_holder_is_unknown_is_busy(crew) -> None:
    slot, chat = crew.chat()
    crew.state.sessions.turn_holder = lambda _key: None
    record = await crew.running(slot)
    refused = await _post(crew, chat, {"response_id": record.response_id}, 409)
    assert refused["error"]["code"] == "chat_busy"
    assert crew.stops.calls == [] and _cards(slot) == 0


@pytest.mark.asyncio
async def test_a_scheduled_runs_retry_is_not_stopped_by_the_first_attempts_id(crew) -> None:
    slot, _chat = crew.chat("cron-j1")
    slot.linked_session_key = "cron:j1"
    slot._linked_session_busy = lambda key: key == "cron:j1"
    asked: list[str] = []

    async def _cancel(job_id: str) -> bool:
        asked.append(job_id)
        return True

    crew.state.crons = SimpleNamespace(cancel=_cancel)
    assert stream.open_run(crew.state, "cron:j1") is not None
    first = stream.running(crew.state, slot.key)
    chat, body = crew.id_of(slot), {"response_id": first.response_id}
    stream.close_turn(crew.state, slot.key, first.turn, "incomplete")
    await _post(crew, chat, body, 410)
    assert stream.open_run(crew.state, "cron:j1") is not None
    second = stream.running(crew.state, slot.key)
    await _post(crew, chat, body, 410)
    assert asked == []
    await _post(crew, chat, {"response_id": second.response_id}, 200)
    assert asked == ["j1"]


@pytest.mark.asyncio
async def test_a_repeat_after_the_run_lost_its_session_is_answered_as_stopped(crew) -> None:
    slot, _chat = crew.chat("cron-j1")
    slot.linked_session_key = "cron:j1"
    slot._linked_session_busy = lambda key: key == "cron:j1"

    async def _cancel(_job_id: str) -> bool:
        slot._linked_session_busy = lambda _key: False
        return True

    crew.state.crons = SimpleNamespace(cancel=_cancel)
    assert stream.open_run(crew.state, "cron:j1") is not None
    body = {"response_id": stream.running(crew.state, slot.key).response_id}
    for _ in range(2):
        assert (await _post(crew, crew.id_of(slot), body, 200))["status"] == "cancelling"


@pytest.mark.asyncio
@pytest.mark.parametrize("calls", [0, 1, 2])
async def test_a_stop_the_agent_does_not_confirm_ends_cancelled(crew, monkeypatch, calls) -> None:
    """The session is restarted under the turn, whose runner reads a dead process."""
    from kiro_crew.dashboard import crew_api_chat_turn_events

    published: list[str] = []
    monkeypatch.setattr(
        crew_api_chat_turn_events,
        "publish_chat_turn_end",
        lambda _state, _slot, _turn, result: published.append(result),
    )
    slot, chat = crew.chat()
    client = crew.state.sessions.get_or_create.return_value[0]
    whole = client.stream

    async def _dies(message: Any):
        async for event in whole(message):
            if event.kind == EVENT_COMPLETE:
                raise AcpError("Cancel grace window exceeded; agent unresponsive")
            yield event

    client.stream = _dies
    record = await crew.running(slot)

    outcomes = ["hard"]

    async def _hard(_key: str, *, on_hard: Any, **_kwargs: Any) -> str:
        await on_hard()
        return outcomes.pop()

    crew.state.sessions.stop_turn = _hard
    for _ in range(calls):
        await _post(crew, chat, {"response_id": record.response_id}, 200)
    assert _cards(slot) == min(calls, 1)
    crew.engine.go.set()
    await async_wait_until(lambda: record.result is not None)
    assert record.result == ("cancelled" if calls else "failed")
    # The instance's event stream says the same of the turn.
    assert published == [record.result]


@pytest.mark.asyncio
async def test_a_repeat_never_resets_the_session_and_keeps_the_queue(crew) -> None:
    slot, chat = crew.chat()
    record = await crew.running(slot)
    waiting = await crew.post(chat, {"text": "next"})
    assert waiting["status"] == "queued"
    crew.stops.ack.clear()
    body = {"response_id": record.response_id}
    first = asyncio.ensure_future(_post(crew, chat, body, 200))
    await async_wait_until(lambda: crew.stops.calls)
    for _ in range(3):
        assert (await _post(crew, chat, body, 200))["status"] == "cancelling"
    assert len(crew.stops.calls) == 1 and _cards(slot) == 1
    assert [entry["content"] for entry in slot._queue] == ["next"]
    crew.stops.ack.set()
    await _within(first)
    await crew.settle(slot)
    assert "next" in crew.engine.prompts[-1]


@pytest.mark.asyncio
async def test_a_call_that_met_an_interrupt_which_was_then_refused_can_stop_the_turn(crew) -> None:
    slot, chat = crew.chat()
    record = await crew.running(slot)
    body = {"response_id": record.response_id}
    # The dashboard's interrupt claims the stop before it reads its body, and gives the
    # claim back when it refuses that body.
    slot._stop_state = "soft_pending"
    assert (await _post(crew, chat, body, 200))["status"] == "cancelling"
    assert crew.stops.calls == [] and record.result is None
    slot._stop_state = "idle"
    assert (await _post(crew, chat, body, 200))["status"] == "cancelling"
    assert len(crew.stops.calls) == 1
    await crew.settle(slot)
    assert record.result == "cancelled"


@pytest.mark.asyncio
async def test_a_turn_that_ends_by_itself_during_the_stop_is_answered_as_stopped(crew) -> None:
    slot, chat = crew.chat()
    record = await crew.running(slot)
    crew.stops.outcome = "idle"
    crew.stops.ack.clear()
    call = asyncio.ensure_future(_post(crew, chat, {"response_id": record.response_id}, 200))
    await async_wait_until(lambda: crew.stops.calls)
    crew.engine.go.set()
    await async_wait_until(lambda: record.result is not None)
    crew.stops.ack.set()
    assert (await _within(call))["status"] == "cancelling"
    assert record.result == "completed"


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before", "typed", "during"])
async def test_a_compacting_chat_is_busy(crew, when) -> None:
    slot, chat = crew.chat()
    record = await crew.running(slot)
    if when == "before":
        crew.state.sessions.is_compacting = lambda _key: True
    elif when == "typed":
        slot._compact_command_turn = True
    else:
        crew.stops.outcome = "compacting"
    for _ in range(2):
        refused = await _post(crew, chat, {"response_id": record.response_id}, 409)
        assert refused["error"]["code"] == "chat_busy"
    assert record.result is None and slot.running
    if when != "during":
        assert crew.stops.calls == [] and _cards(slot) == 0


@pytest.mark.asyncio
async def test_a_typed_compact_that_acknowledges_late_keeps_its_session(crew, cfg) -> None:
    """The real session manager: a stop not acknowledged in its budget resets the session."""
    slot, chat = crew.chat()
    record = await crew.running(slot)
    slot._compact_command_turn = True
    manager = SessionManager(cfg, provider_factory=_mock_provider_factory())
    provider, _, _ = await manager.get_or_create("dashboard:c1")

    async def _late(*, wait_ack_timeout: float) -> str:
        return "acked" if wait_ack_timeout > cfg.agent.soft_stop_budget_secs else "timeout"

    provider.cancel = _late
    crew.state.sessions.stop_turn = manager.stop_turn
    path = CANCEL_PATH.replace("{chat_id}", chat)
    try:
        resp = await _within(crew.http.post(path, json={"response_id": record.response_id}))
        assert manager.has_session("dashboard:c1")
        assert manager._sessions["dashboard:c1"].provider is provider
        assert (resp.status, (await resp.json())["error"]["code"]) == (409, "chat_busy")
    finally:
        await manager.close_all()


@pytest.mark.asyncio
async def test_a_turn_that_took_no_stop_is_busy(crew, monkeypatch) -> None:
    slot, chat = crew.chat()
    record = await crew.running(slot)

    async def _still_runs(*_args: Any) -> bool:
        return False

    monkeypatch.setattr(chat_handlers, "_end_runner_past_its_provider_turn", _still_runs)
    crew.stops.outcome = "idle"
    refused = await _post(crew, chat, {"response_id": record.response_id}, 409)
    assert refused["error"]["code"] == "chat_busy"
    assert record.result is None


@pytest.mark.asyncio
async def test_a_refusal_of_the_dashboards_stop_is_kept(crew, monkeypatch) -> None:
    slot, chat = crew.chat()
    record = await crew.running(slot)

    async def _refuses(*_args: Any, **kwargs: Any) -> dict[str, Any]:
        assert kwargs["escalate"] is False
        return {"ok": False, "error": "pause not saved", "code": "cron_pause_not_saved"}

    monkeypatch.setattr(chat_handlers, "stop_slot_turn_for_person", _refuses)
    resp = await _within(
        crew.http.post(
            CANCEL_PATH.replace("{chat_id}", chat), json={"response_id": record.response_id}
        )
    )
    assert resp.status == 409
    assert (await resp.json())["error"]["code"] == "cron_pause_not_saved"


# ── which chat, which body, who ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_unknown_or_closed_chat_is_404(crew, monkeypatch) -> None:
    slot, chat = crew.chat()
    record = await crew.running(slot)
    body = {"response_id": record.response_id}
    for unknown in ("chat_" + "0" * 32, "c1"):
        assert (await _post(crew, unknown, body, 404))["error"]["code"] == "not_found"
    real = turn_stop._may_cancel_cron_run

    async def _closes(*args: Any) -> bool:
        slot._closing += 1
        return await real(*args)

    monkeypatch.setattr(chat_handlers, "_may_cancel_cron_run", _closes)
    assert (await _post(crew, chat, body, 404))["error"]["code"] == "not_found"
    assert crew.stops.calls == []
    slot._closing -= 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        "",
        "[]",
        "{",
        {},
        {"response_id": None},
        {"response_id": "resp_1"},
        {"response_id": OTHER + "\n"},
        {"response_id": OTHER, "force": True},
    ],
)
async def test_a_body_that_is_not_one_response_id_is_400(crew, body) -> None:
    _slot, chat = crew.chat()
    assert (await _post(crew, chat, body, 400))["error"]["code"] == "invalid_request"


@pytest.mark.asyncio
async def test_a_body_not_labelled_json_is_415_and_one_too_large_413(crew, monkeypatch) -> None:
    slot, chat = crew.chat()
    record = await crew.running(slot)
    body = {"response_id": record.response_id}
    refused = await _post(crew, chat, body, 415, {"Content-Type": "text/plain"})
    assert refused["error"]["code"] == "unsupported_media_type"
    monkeypatch.setattr(cancel, "BODY_MAX", 8)
    refused = await _post(crew, chat, body, 413)
    assert refused["error"]["code"] == "payload_too_large"
    assert crew.stops.calls == [] and slot.running


@pytest.mark.asyncio
@pytest.mark.parametrize("header", ["X-Test-User", "X-Test-Grant"])
async def test_anyone_but_the_machine_owner_is_403(crew, header) -> None:
    slot, chat = crew.chat()
    record = await crew.running(slot)
    refused = await _post(
        crew, chat, {"response_id": record.response_id}, 403, {header: "someone-else"}
    )
    assert refused["error"]["code"] == "owner_only"
    assert crew.stops.calls == [] and slot.running


# ── the contract ─────────────────────────────────────────────────────────────


def test_the_route_is_one_row_in_every_table() -> None:
    key = ("POST", CANCEL_PATH)
    # Served to an app on a turn it started in its own chat (``crew_api_app_chats``).
    assert key in crew_api_auth.APP_SERVED_ROUTES
    assert crew_api_auth.OWNER_ONLY_PUBLIC_ROUTES[CANCEL_PATH] == cancel.OPERATION
    assert route_access.ROUTES[key].action == cancel.OPERATION
    public = yaml.safe_load((_SPEC / "crew-public.yaml").read_text(encoding="utf-8"))
    op = public["paths"][CANCEL_PATH]["post"]
    assert op["x-crew-available-to"] == ["owner", "app"]
    assert op["x-crew-scope"] == "chats:write"


@pytest.mark.asyncio
async def test_the_answer_fits_the_contract(crew) -> None:
    slot, chat = crew.chat()
    record = await crew.running(slot)
    components = yaml.safe_load((_SPEC / "components.yaml").read_text(encoding="utf-8"))
    schema = {"$ref": "#/components/schemas/ChatCancel", "components": components["components"]}
    answer = await _post(crew, chat, {"response_id": record.response_id}, 200)
    Draft202012Validator(schema).validate(answer)
    assert stream.running(crew.state, slot.key) in (None, record)
