"""A KAS engine's hooks question is answered when no turn is there to read it.

A background engine told hooks are on asks its client for the hooks of every tool call and
of every background command that ends, and waits for each answer with no limit. These
tests drive the real ``AcpRuntime._reader_loop`` and read what it wrote to the engine.
"""

from __future__ import annotations

import json

import pytest
from acp_runtime_helpers import _drain, _feed, _make_runtime, _start_reader, _stop_reader

from kiro_crew.acp import kas_wire
from kiro_crew.acp.session_frame_queue import SessionFrameQueue
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS
from kiro_crew.testing.wait import async_wait_until

_LIST = kas_wire.METHOD_HOOKS_LIST
_START = kas_wire.METHOD_HOOKS_SESSION_START
_EXECUTE = kas_wire.METHOD_HOOKS_EXECUTE
_ENDED = {"trigger": "postToolUse", "toolId": "execute_bash"}


def _question(req_id: int, session_id: str, method: str = _LIST) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "method": method,
        "params": {"sessionId": session_id, **_ENDED},
    }


class _Engine:
    """A runtime over a fake engine, and the answers the engine was sent."""

    def __init__(self, backend: str = ACP_BACKEND_KAS) -> None:
        self.rt, self._reader, self._proc = _make_runtime()
        self.rt._acp_backend = backend
        self.queue = SessionFrameQueue()
        self.queue.parked = True
        self.rt._session_queues["sA"] = self.queue

    async def __aenter__(self) -> _Engine:
        self._task = await _start_reader(self.rt)
        return self

    async def __aexit__(self, *_exc) -> None:
        await _stop_reader(self._task)

    async def ask(self, frame: dict) -> None:
        _feed(self._reader, frame)
        await _drain(self._reader)

    def answers(self) -> dict[int, dict]:
        sent = [json.loads(call.args[0]) for call in self._proc.stdin.write.call_args_list]
        return {frame["id"]: frame for frame in sent if "method" not in frame}

    async def answer_to(self, req_id: int) -> dict:
        await async_wait_until(lambda: req_id in self.answers())
        return self.answers()[req_id]


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "empty"), [(_LIST, {"hooks": []}), (_START, {"results": []})])
async def test_an_idle_sessions_question_is_answered_empty(runtime_fabric_on, method, empty):
    async with _Engine() as engine:
        await engine.ask(_question(7, "sA", method))

        assert (await engine.answer_to(7))["result"] == empty
        assert engine.queue.empty(), "the next turn would read a question already answered"


@pytest.mark.asyncio
async def test_a_session_the_engine_opened_itself_is_answered(runtime_fabric_on):
    async with _Engine() as engine:
        await engine.ask(_question(7, "a-workflow-step"))

        assert (await engine.answer_to(7))["result"] == {"hooks": []}


@pytest.mark.asyncio
async def test_a_running_turn_answers_its_own_question(runtime_fabric_on):
    """The return gate holds that answer, so the reader must not give it."""
    async with _Engine() as engine:
        engine.rt.mark_turn_active("sA", True)
        await engine.ask(_question(7, "sA"))

        assert engine.queue.get_nowait().id == 7
        assert engine.answers() == {}


@pytest.mark.asyncio
async def test_a_question_the_turn_left_unread_is_answered_when_it_ends(runtime_fabric_on):
    async with _Engine() as engine:
        engine.rt.mark_turn_active("sA", True)
        await engine.ask(_question(7, "sA"))
        await engine.ask({"jsonrpc": "2.0", "method": "x/note", "params": {"sessionId": "sA"}})
        await engine.ask(_question(8, "sA"))
        engine.rt.mark_turn_active("sA", False)

        assert (await engine.answer_to(7))["result"] == {"hooks": []}
        assert (await engine.answer_to(8))["result"] == {"hooks": []}
        assert engine.queue.get_nowait().method == "x/note"
        engine.queue.task_done()
        assert engine.queue.empty()
        assert engine.queue._unfinished_tasks == 0


@pytest.mark.asyncio
async def test_a_request_to_run_a_hook_is_left_as_it_was(runtime_fabric_on):
    async with _Engine() as engine:
        await engine.ask(_question(7, "sA", _EXECUTE))

        assert engine.queue.get_nowait().id == 7
        assert engine.answers() == {}


@pytest.mark.asyncio
async def test_another_harness_is_left_as_it_was(runtime_fabric_on):
    async with _Engine(ACP_BACKEND_CLAUDE) as engine:
        await engine.ask(_question(7, "sA"))

        assert engine.queue.get_nowait().id == 7
        assert engine.answers() == {}


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_off")
async def test_with_the_fabric_off_the_question_stays_on_the_queue():
    async with _Engine() as engine:
        await engine.ask(_question(7, "sA"))
        engine.rt.mark_turn_active("sA", False)

        assert engine.queue.get_nowait().id == 7
        assert engine.answers() == {}
