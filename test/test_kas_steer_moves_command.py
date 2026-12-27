"""A person's steer moves the running command of a KAS turn to the background.

A real ``AcpSessionHandle`` runs a real prompt over the fake runtime of
``test_kas_background_jobs``, so every frame goes through the runtime's reader and the
turn's own dispatch loop. :class:`_Chat` answers a move as KAS 0.66.179 does
(``fixtures/acp_frames/kas/jobs-move-cancel-all-live.jsonl``): the job's ``running``
update, the card naming the job, then ``moved``, and no end for the call itself.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from types import SimpleNamespace
from typing import Any

import pytest
from chat_test_helpers import _make_state
from pending_steer_helpers import _running, _send
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _peer_target,
    _slot,
    _steerable,
)
from test_kas_background_jobs import _CAPS, SID, _feed, _info, _session, _stop, _update

from kiro_crew.acp import kas_steer_move
from kiro_crew.acp.session_frame_queue import SessionFrameQueue
from kiro_crew.acp.session_handle_agent_turns import KasJobsFrameQueue
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import (
    EVENT_STEER_CONSUMED,
    METHOD_REQUEST_PERMISSION,
    wrap_user_message,
)
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.agent_sdk.background_job_contract import MOVED_JOBS
from kiro_crew.agent_sdk.steer_origin import STEER_ORIGIN_AUTOMATION, STEER_ORIGIN_USER
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.dashboard import responsive_chat
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout

KEY = "dashboard:chat-1"
STEER = "_session/steer"
GRACE = kas_steer_move._GRACE_TICKS


class _Ticks:
    """The loop's clock: each sleep parks until a test releases it."""

    def __init__(self) -> None:
        self.parked: list[asyncio.Future[None]] = []

    async def __call__(self, secs: float) -> None:
        assert secs == kas_steer_move._TICK_SECS
        gate: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self.parked.append(gate)
        await gate


class _Chat:
    """One KAS chat with a turn running, and the engine on the other end of its pipe."""

    def __init__(self, ticks: _Ticks, rt: Any, reader: Any, proc: Any, handle: Any) -> None:
        self.ticks, self.rt, self.reader, self.handle = ticks, rt, reader, handle
        self.sent: list[dict[str, Any]] = []
        #: What the engine answers a move with; None answers nothing.
        self.move_answer: dict[str, Any] | None = {"result": {"outcome": "moved"}}
        #: Whether the model reads a steer while the steer's write still drains.
        self.reads_at_write = False
        self.read = 0
        proc.stdin.drain.side_effect = self._drained
        self.turn: asyncio.Task[None] | None = None
        proc.stdin.write.side_effect = self._written

    def _written(self, data: bytes) -> None:
        for line in data.decode().splitlines():
            frame = json.loads(line)
            self.sent.append(frame)
            if frame.get("method") == bt.METHOD_JOB_MOVE and self.move_answer is not None:
                self._answer_move(frame, self.move_answer)

    async def _drained(self) -> None:
        if self.reads_at_write and self.sent[-1].get("method") == STEER:
            await self.read_steers()

    def _answer_move(self, frame: dict[str, Any], answer: dict[str, Any]) -> None:
        call = frame["params"]["toolCallId"]
        if (answer.get("result") or {}).get("outcome") == "moved":
            job = f"job-{call}"
            _feed(
                self.reader,
                {
                    "method": "_kiro/job/update",
                    "params": {"sessionId": SID, "id": job, "kind": "shell", "status": "running"},
                },
            )
            self.update(call, "in_progress", job={"id": job, "kind": "shell"})
        _feed(self.reader, {"id": frame["id"], **answer})

    @property
    def moves(self) -> list[str]:
        """The calls the engine was asked to move, in order."""
        return [f["params"]["toolCallId"] for f in self._frames(bt.METHOD_JOB_MOVE)]

    def _frames(self, method: str) -> list[dict[str, Any]]:
        return [f for f in self.sent if f.get("method") == method]

    async def prompt(self) -> None:
        """Start a turn, and return once its prompt is written."""
        before = len(self._frames("session/prompt"))

        async def _read() -> None:
            async for event in self.handle.prompt("go", timeout=default_timeout()):
                self.read += event.kind == EVENT_STEER_CONSUMED

        self.turn = asyncio.ensure_future(_read())
        await async_wait_until(
            lambda: len(self._frames("session/prompt")) > before and self.handle._prompt_written,
            describe=lambda: f"sent {self.sent}",
        )

    async def end_turn(self) -> None:
        _feed(self.reader, _info("turn_end", stopReason="end_turn"))
        prompt_id = self._frames("session/prompt")[-1]["id"]
        _feed(self.reader, {"id": prompt_id, "result": {"stopReason": "end_turn"}})
        assert self.turn is not None
        await await_until(self.turn, what="the turn's end")

    async def start_call(
        self, call: str, kind: str = "execute", title: str = "Build it", *, runs: bool = True
    ) -> None:
        """Open *call*'s card as KAS does, ``pending``, and unless *runs* is false run it."""
        raw = {"command": f"make {call}"} if kind == "execute" else {"seconds": 60}
        _feed(
            self.reader,
            _update(
                {
                    "sessionUpdate": "tool_call",
                    "toolCallId": call,
                    "title": title,
                    "kind": kind,
                    "status": "pending",
                    "rawInput": raw,
                }
            ),
        )
        await async_wait_until(lambda: call in self.open_calls(), describe=self.open_calls)
        if runs:
            await self.run_call(call)

    async def run_call(self, call: str) -> None:
        """KAS reports the call running, which it does once the call is approved."""
        self.update(call, "in_progress")
        await async_wait_until(
            lambda: dict(self.handle._tool_tracker.states())[call].running,
            describe=lambda: f"{call} never ran",
        )

    async def ask(self, call: str, request_id: int) -> None:
        """KAS asks for approval of *call*."""
        _feed(
            self.reader,
            {
                "id": request_id,
                "method": METHOD_REQUEST_PERMISSION,
                "params": {
                    "sessionId": SID,
                    "toolCall": {"toolCallId": call, "title": f"make {call}"},
                    "options": [
                        {"optionId": "accept", "kind": "allow_once", "name": "Allow"},
                        {"optionId": "reject", "kind": "reject_once", "name": "Deny"},
                    ],
                },
            },
        )
        await async_wait_until(
            lambda: call in self.handle._held_calls()[0], describe=lambda: "no ask waits"
        )

    def open_calls(self) -> list[str]:
        return [call for call, _state in self.handle._tool_tracker.states()]

    def update(self, call: str, status: str, job: dict[str, Any] | None = None) -> None:
        kiro: dict[str, Any] = {"toolOrigin": "default"}
        if job is not None:
            kiro["job"] = job
        frame = {
            "sessionUpdate": "tool_call_update",
            "toolCallId": call,
            "status": status,
            "_meta": {"kiro": kiro},
        }
        if status == "completed":
            frame["rawOutput"] = "Output:\nBUILT\n\nExit Code: 0"
        _feed(self.reader, _update(frame))

    async def end_call(self, call: str) -> None:
        self.update(call, "completed")
        await async_wait_until(lambda: call not in self.open_calls(), describe=self.open_calls)

    async def read_steers(self, *texts: str) -> None:
        """The model's next call reads *texts*, each named by a frame as it was sent."""
        want = self.read + len(texts or (1,))
        for text in texts or ("what is 2+2?",):
            _feed(self.reader, _info("steering_injected", content=wrap_user_message(text)))
        await async_wait_until(lambda: self.read == want, describe=lambda: f"read {self.read}")

    async def tick(self, count: int = 1) -> None:
        """Release *count* ticks; each has done its work when this returns: the loop
        waits for the next one, has ended, or waits for the engine to answer a move."""
        for _ in range(count):
            await async_wait_until(lambda: self.ticks.parked, describe=lambda: "no tick waits")
            asked = len(self.moves)
            self.ticks.parked.pop().set_result(None)
            await async_wait_until(
                lambda: self.ticks.parked
                or self.handle._steer_move_task.done()
                or (self.move_answer is None and len(self.moves) > asked),
                describe=lambda: f"moves {self.moves}",
            )


@contextlib.asynccontextmanager
async def _chat(monkeypatch: pytest.MonkeyPatch, queue: Any = None) -> Any:
    ticks = _Ticks()
    monkeypatch.setattr(kas_steer_move, "_sleep", ticks)
    rt, reader, proc, handle, task = await _session(queue or KasJobsFrameQueue())
    rt._agent_capabilities = _CAPS
    handle._session_key = KEY
    bt.record_session_jobs(KEY, True)
    chat = _Chat(ticks, rt, reader, proc, handle)
    try:
        await chat.prompt()
        yield chat
    finally:
        left = [t for t in (chat.turn, handle._steer_move_task) if t is not None]
        for one in left:
            one.cancel()
        await asyncio.gather(*left, return_exceptions=True)
        await _stop(task)


@pytest.mark.asyncio
async def test_a_persons_steer_moves_the_running_command_after_the_grace(monkeypatch):
    async with _chat(monkeypatch) as chat:
        await chat.start_call("cmd-1")
        assert await chat.handle.steer("what is 2+2?") is True
        await chat.tick(GRACE - 1)
        assert chat.moves == []
        await chat.tick()
        steer_at = [f.get("method") for f in chat.sent].index(STEER)
        [move] = [f for f in chat.sent[steer_at:] if f.get("method") == bt.METHOD_JOB_MOVE]
        assert move["params"] == {"toolCallId": "cmd-1", "sessionId": SID}
        # The command goes on as a job; the steer is read, and the loop ends.
        assert [t.tool_call_id for t in bt.STORE.running(SID)] == ["cmd-1"]
        await chat.read_steers()
        await chat.tick()
        assert chat.handle._steer_move_task.done()
        assert chat.moves == ["cmd-1"]


@pytest.mark.asyncio
async def test_steer_returns_while_the_move_hangs(monkeypatch):
    async with _chat(monkeypatch) as chat:
        chat.move_answer = None
        await chat.start_call("cmd-1")
        assert await chat.handle.steer("one") is True
        await chat.tick(GRACE)
        assert chat.moves == ["cmd-1"] and not chat.handle._steer_move_task.done()
        second = asyncio.ensure_future(chat.handle.steer("two"))
        assert await await_until(second, what="a steer during the move") is True
        assert chat.moves == ["cmd-1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["error", "timeout", "runtime dead"])
async def test_a_failed_move_never_fails_the_steer(monkeypatch, caplog, failure):
    caplog.set_level(logging.INFO, logger=kas_steer_move.__name__)
    async with _chat(monkeypatch) as chat:
        chat.move_answer = None
        if failure == "error":
            chat.move_answer = {"error": {"code": -32000, "message": "no such call"}}
        elif failure == "timeout":
            monkeypatch.setattr(kas_steer_move, "_MOVE_TIMEOUT_SECS", 0)
        await chat.start_call("cmd-1")
        assert await chat.handle.steer("what is 2+2?") is True
        await chat.tick(GRACE)
        if failure == "runtime dead":
            chat.rt._mark_dead("the engine exited")
        if failure != "error":  # a silent engine is asked nothing more
            await await_until(chat.handle._steer_move_task, what="the loop's end")
        else:
            await async_wait_until(lambda: chat.ticks.parked, describe=lambda: "the loop ended")
            await chat.tick(GRACE)  # asked once, whatever the answer
        assert chat.moves == ["cmd-1"]
        lines = [r for r in caplog.records if r.name == kas_steer_move.__name__]
        assert [r.levelno for r in lines] == [logging.WARNING]


@pytest.mark.asyncio
@pytest.mark.parametrize("gate", ["automation", "auto background off", "no record", "no jobs"])
async def test_nothing_moves(monkeypatch, gate):
    queue = SessionFrameQueue() if gate == "no jobs" else KasJobsFrameQueue()
    async with _chat(monkeypatch, queue) as chat:
        if gate == "auto background off":
            bt.record_session_jobs(KEY, MOVED_JOBS)
        elif gate == "no record":  # 1,024 later starts pushed it out
            bt.restore_session_jobs(KEY, None)
        await chat.start_call("cmd-1")
        origin = STEER_ORIGIN_AUTOMATION if gate == "automation" else STEER_ORIGIN_USER
        assert await chat.handle.steer("still going?", origin=origin) is True
        assert chat.handle._steer_move_task is None


@pytest.mark.asyncio
async def test_a_command_that_ends_in_the_grace_is_not_moved(monkeypatch):
    async with _chat(monkeypatch) as chat:
        await chat.start_call("cmd-1")
        await chat.handle.steer("what is 2+2?")
        await chat.tick(GRACE - 1)
        await chat.end_call("cmd-1")
        await chat.tick(GRACE)
        assert chat.moves == []


@pytest.mark.asyncio
async def test_a_command_started_before_the_steer_was_read_is_moved_and_one_after_is_not(
    monkeypatch,
):
    async with _chat(monkeypatch) as chat:
        await chat.handle.steer("what is 2+2?")  # the model is still writing
        await chat.tick(GRACE)
        await chat.start_call("cmd-1")
        # The check that finds it may come right after its start, so it counts as none.
        await chat.tick(GRACE)
        assert chat.moves == []
        await chat.tick()
        assert chat.moves == ["cmd-1"]
        await chat.read_steers()
        await chat.start_call("cmd-2")
        await chat.tick()
        assert chat.handle._steer_move_task.done()
        assert chat.moves == ["cmd-1"]


@pytest.mark.asyncio
async def test_every_parallel_command_is_moved_and_no_other_tool(monkeypatch):
    async with _chat(monkeypatch) as chat:
        await chat.start_call("cmd-1")
        await chat.start_call("mcp-1", kind="other", title="Search the docs")
        await chat.start_call("wait-1", kind="other", title="wait")
        await chat.start_call("cmd-2")
        await chat.handle.steer("what is 2+2?")
        await chat.tick(GRACE + 1)
        assert chat.moves == ["cmd-1", "cmd-2"]


@pytest.mark.asyncio
async def test_commands_waiting_for_approval_are_moved_only_once_they_run(monkeypatch):
    """KAS asks for one approval at a time, so the second card is open with no ask."""
    async with _chat(monkeypatch) as chat:
        await chat.start_call("cmd-1", runs=False)
        await chat.start_call("cmd-2", runs=False)
        await chat.ask("cmd-1", 90)
        await chat.handle.steer("what is 2+2?")
        await chat.tick(GRACE + 2)
        assert chat.moves == []
        assert await chat.handle.approve_tool(90) is True
        await chat.run_call("cmd-1")
        await chat.ask("cmd-2", 91)
        await chat.tick(GRACE)
        assert chat.moves == []
        await chat.tick()
        assert chat.moves == ["cmd-1"]
        assert await chat.handle.approve_tool(91) is True
        await chat.run_call("cmd-2")
        await chat.tick(GRACE)
        assert chat.moves == ["cmd-1"]
        await chat.tick()
        assert chat.moves == ["cmd-1", "cmd-2"]


@pytest.mark.asyncio
async def test_a_running_command_an_ask_names_is_not_moved(monkeypatch):
    """A command outside the workspace is asked about again after it reports running."""
    async with _chat(monkeypatch) as chat:
        await chat.start_call("cmd-1")
        await chat.ask("cmd-1", 90)
        await chat.handle.steer("what is 2+2?")
        await chat.tick(GRACE + 2)
        assert chat.moves == []


@pytest.mark.asyncio
async def test_a_moved_command_is_not_asked_again(monkeypatch):
    async with _chat(monkeypatch) as chat:
        await chat.start_call("cmd-1")
        await chat.handle.steer("one")
        first = chat.handle._steer_move_task
        await chat.handle.steer("two")
        assert chat.handle._steer_move_task is first
        await chat.tick(GRACE + 1)
        await chat.read_steers("one", "two")
        await chat.tick()
        assert first.done()
        # The engine sent no end for the call, so the turn still holds it open.
        assert chat.open_calls() == ["cmd-1"]
        await chat.handle.steer("three")
        assert chat.handle._steer_move_task is not first
        await chat.tick(GRACE + 1)
        assert chat.moves == ["cmd-1"]


@pytest.mark.asyncio
async def test_stop_drops_the_move(monkeypatch):
    async with _chat(monkeypatch) as chat:
        await chat.start_call("cmd-1")
        await chat.handle.steer("what is 2+2?")
        await chat.tick(GRACE - 1)
        await chat.handle.cancel()
        await chat.tick()
        assert chat.handle._steer_move_task.done()
        assert chat.moves == []


@pytest.mark.asyncio
async def test_a_steer_the_last_turn_left_unread_moves_nothing_in_the_next(monkeypatch):
    async with _chat(monkeypatch) as chat:
        await chat.handle.steer("one")
        await chat.end_turn()
        await chat.prompt()
        await chat.start_call("cmd-2")
        await chat.tick()
        assert chat.handle._steer_move_task.done()
        await chat.handle.steer("two")
        await chat.tick(GRACE)
        assert chat.moves == ["cmd-2"]


@pytest.mark.asyncio
async def test_a_command_on_its_way_out_is_reported_until_the_model_can_read(monkeypatch):
    """What a Bot's chat asks before it cancels the turn over an unread steer."""
    async with _chat(monkeypatch) as chat:
        client = AcpSessionProvider(chat.handle, chat.rt, session_key=KEY)
        await chat.handle.steer("what is 2+2?")
        assert not client.steer_moving_command  # nothing runs
        await chat.tick()
        await chat.start_call("late")
        assert client.steer_moving_command  # started after the steer, not moved yet
        await chat.tick(GRACE + 1)
        assert chat.moves == ["late"]
        assert client.steer_moving_command  # moved: the model reads the steer now
        await chat.tick()
        assert not client.steer_moving_command  # it had its time and did not
        await chat.start_call("second")
        assert client.steer_moving_command
        await chat.read_steers()
        assert not client.steer_moving_command


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [
        {"error": {"code": -32603, "message": "no"}},
        {"result": {"outcome": "move_failed"}},
        {"result": {"outcome": "not_movable"}},
        {"result": {}},
    ],
)
async def test_a_command_whose_move_failed_is_not_on_its_way_out(monkeypatch, answer):
    async with _chat(monkeypatch) as chat:
        client = AcpSessionProvider(chat.handle, chat.rt, session_key=KEY)
        chat.move_answer = answer
        await chat.start_call("cmd-1")
        await chat.handle.steer("what is 2+2?")
        assert client.steer_moving_command
        await chat.tick(GRACE)
        assert chat.moves == ["cmd-1"]
        assert not client.steer_moving_command


@pytest.mark.asyncio
async def test_a_command_is_on_its_way_out_until_its_move_is_answered(monkeypatch):
    """KAS names the job before it answers, so the call is a job while the move waits."""
    async with _chat(monkeypatch) as chat:
        client = AcpSessionProvider(chat.handle, chat.rt, session_key=KEY)
        chat.move_answer = None
        await chat.start_call("cmd-1")
        await chat.handle.steer("what is 2+2?")
        await chat.tick(GRACE)
        assert chat.moves == ["cmd-1"]
        chat.update("cmd-1", "in_progress", job={"id": "job-1", "kind": "shell"})
        await async_wait_until(lambda: bt.STORE.running(SID), describe=lambda: "no job")
        assert kas_steer_move._running_commands(chat.handle) == []
        assert client.steer_moving_command


@pytest.mark.asyncio
async def test_a_silent_engine_holds_the_cancel_back_for_one_move_only(monkeypatch):
    async with _chat(monkeypatch) as chat:
        client = AcpSessionProvider(chat.handle, chat.rt, session_key=KEY)
        chat.move_answer = None
        monkeypatch.setattr(kas_steer_move, "_MOVE_TIMEOUT_SECS", 0)
        await chat.start_call("cmd-1")
        await chat.start_call("cmd-2")
        await chat.handle.steer("what is 2+2?")
        await chat.tick(GRACE)
        await await_until(chat.handle._steer_move_task, what="the loop's end")
        assert chat.moves == ["cmd-1"]
        assert not client.steer_moving_command


@pytest.mark.asyncio
async def test_a_command_whose_job_would_be_stopped_at_once_stays_in_its_turn(monkeypatch):
    """One place is left under the job cap: the first command takes it."""
    async with _chat(monkeypatch) as chat:
        client = AcpSessionProvider(chat.handle, chat.rt, session_key=KEY)
        for n in range(bt.MAX_RUNNING_JOBS - 1):
            bt.STORE.upsert("other", bt.BACKEND_KAS, f"j{n}", status=bt.STATUS_RUNNING)
        dash_bt.install(SimpleNamespace(_slots={}))
        try:
            await chat.start_call("cmd-1")
            await chat.start_call("cmd-2")
            await chat.handle.steer("what is 2+2?")
            await chat.tick(GRACE)
            assert chat.moves == ["cmd-1"]
            await chat.tick(GRACE + 1)
            assert chat.moves == ["cmd-1"]
            assert not client.steer_moving_command  # a Bot's chat falls back to its cancel
            assert [t.stop_reason for t in bt.STORE.running(SID)] == [None]
            bt.STORE.upsert("other", bt.BACKEND_KAS, "j0", status=bt.STATUS_COMPLETED)
            await chat.tick(GRACE + 1)
            assert chat.moves == ["cmd-1", "cmd-2"]
        finally:
            dash_bt.uninstall()


@pytest.mark.asyncio
async def test_a_steer_read_leaves_a_newer_one_unread(monkeypatch):
    async with _chat(monkeypatch) as chat:
        await chat.handle.steer("one")
        await chat.handle.steer("two")
        await chat.read_steers("one")
        await chat.start_call("cmd-1")
        await chat.tick(GRACE + 1)
        assert chat.moves == ["cmd-1"]
        await chat.read_steers("two")
        await chat.tick()
        assert chat.handle._steer_move_task.done()


@pytest.mark.asyncio
async def test_a_steer_read_while_its_write_drains_moves_nothing_later(monkeypatch):
    async with _chat(monkeypatch) as chat:
        chat.reads_at_write = True
        assert await chat.handle.steer("what is 2+2?") is True
        assert chat.read == 1
        await chat.start_call("cmd-1")  # the model's answer to the message
        await chat.tick()
        assert chat.handle._steer_move_task.done()
        assert chat.moves == []


@pytest.mark.asyncio
async def test_the_grace_starts_when_the_steer_is_written(monkeypatch):
    """Another frame holds the pipe: a steer that waits for it, or is cancelled as it
    waits, is not one KAS has."""
    async with _chat(monkeypatch) as chat:
        await chat.start_call("cmd-1")
        numbered = chat.rt._next_id
        async with chat.rt._stdin_write_lock():
            dropped = asyncio.ensure_future(chat.handle.steer("one"))
            waits = asyncio.ensure_future(chat.handle.steer("two"))
            await async_wait_until(
                lambda: chat.rt._next_id == numbered + 2,
                describe=lambda: "a steer does not wait for the pipe",
            )
            dropped.cancel()
            await asyncio.gather(dropped, return_exceptions=True)
            assert chat.handle._steer_move_task is None
        assert await await_until(waits, what="the steer's write") is True
        assert len(chat.handle._steers_unread) == 1
        await chat.tick(GRACE)
        assert chat.moves == ["cmd-1"]


@pytest.mark.asyncio
async def test_unread_steers_are_bounded_and_go_with_their_turn(monkeypatch):
    async with _chat(monkeypatch) as chat:
        for n in range(kas_steer_move.STEERS_KEPT + 5):
            await chat.handle.steer(f"note {n}")
        kept = chat.handle._steers_unread
        assert len(kept) == kas_steer_move.STEERS_KEPT
        assert all(isinstance(part, int) for entry in kept for part in entry)
        await chat.end_turn()
        await chat.tick()
        assert chat.handle._steer_move_task.done()
        assert not chat.handle._steers_unread


@pytest.mark.asyncio
async def test_an_unanswered_move_takes_a_place_under_the_job_cap(monkeypatch):
    """Another session's steer asks while this one's job is not in the store yet."""
    async with _chat(monkeypatch) as chat:
        for n in range(bt.MAX_RUNNING_JOBS - 1):
            bt.STORE.upsert("other", bt.BACKEND_KAS, f"j{n}", status=bt.STATUS_RUNNING)
        dash_bt.install(SimpleNamespace(_slots={}))
        try:
            chat.move_answer = None
            await chat.start_call("cmd-1")
            await chat.start_call("cmd-2")
            assert kas_steer_move._running_commands(chat.handle) == ["cmd-1", "cmd-2"]
            await chat.handle.steer("what is 2+2?")
            await chat.tick(GRACE)
            assert chat.moves == ["cmd-1"]
            assert kas_steer_move._running_commands(chat.handle) == []
            [asked] = chat._frames(bt.METHOD_JOB_MOVE)
            _feed(chat.reader, {"id": asked["id"], "result": {"outcome": "not_movable"}})
            await async_wait_until(
                lambda: not kas_steer_move._unanswered, describe=lambda: "no answer read"
            )
            assert kas_steer_move._running_commands(chat.handle) == ["cmd-1", "cmd-2"]
        finally:
            dash_bt.uninstall()


def test_the_grace_is_below_the_bot_chats_cancel():
    """The move goes out, and the model has a second to read the steer, before a Bot's
    chat cancels the turn over it."""
    grace = kas_steer_move._TICK_SECS * kas_steer_move._GRACE_TICKS
    assert grace + 1 <= responsive_chat.STEER_GRACE_SECONDS


@pytest.mark.asyncio
async def test_a_provider_steer_reaches_the_move(monkeypatch):
    """The wrapper a Slack thread and ``spawn_steer`` steer."""
    async with _chat(monkeypatch) as chat:
        provider = AcpSessionProvider(chat.handle, chat.rt, session_key=KEY)
        await chat.start_call("cmd-1")
        assert await provider.steer("what is 2+2?") is True
        await chat.tick(GRACE)
        assert chat.moves == ["cmd-1"]


@pytest.mark.asyncio
async def test_a_peer_steer_reaches_the_handle_as_a_users(monkeypatch, tmp_path):
    """A conductor's instruction (``session_send(steer=true)``) counts as a person's."""
    async with _chat(monkeypatch) as chat:
        await chat.start_call("cmd-1")
        state = _make_state(tmp_path)
        caller = _slot(state, "chat-1")
        target = _running(_peer_target(state, "chat-2", caller))
        client = _steerable(accepted=True)
        client.steer.side_effect = chat.handle.steer
        target._acp_client = client
        await _send(state, caller)
        client.steer.assert_awaited_once()
        await chat.tick(GRACE)
        assert chat.moves == ["cmd-1"]
