"""A Stop on a shared claude chat keeps the steers the model already ran out of the queue.

The shared-runtime twin of the Stop cases in ``test_claude_steering_request``.
claude-agent-acp pushes an ``injected`` steer onto Claude Code's input at priority
``now``: Claude Code ends the running model cycle (its result is the ``usage_update``
carrying ``cost``) and starts the next one with the steer in the conversation. A
``session/cancel`` drops only the steers Claude Code still holds queued, so a steer
a cycle started on is reported consumed when the turn stops, and any other is still
queued by the caller. A codex session keeps reporting nothing on a Stop.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from test_claude_shared_runtime import harness  # noqa: F401 - the fixture below
from test_claude_shared_runtime import _claude_runtime, _Plane

from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import JsonRpcMessage, wrap_user_message

# The claude harness with its adapter argv and release stubbed.
pytestmark = pytest.mark.usefixtures("harness")


def _update(sid: str, update: dict[str, Any]) -> JsonRpcMessage:
    return JsonRpcMessage(method="session/update", params={"sessionId": sid, "update": update})


def _cycle_result(sid: str) -> JsonRpcMessage:
    """The ``usage_update`` claude-agent-acp sends at a model cycle's result."""
    return _update(
        sid,
        {
            "sessionUpdate": "usage_update",
            "used": 15172,
            "size": 1000000,
            "cost": {"amount": 0.065472, "currency": "USD"},
        },
    )


def _answer_text(sid: str) -> JsonRpcMessage:
    return _update(
        sid,
        {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": "On it."},
            "messageId": "msg-1",
        },
    )


async def _shared_claude(tmp_path: Any, sid: str) -> AcpSessionHandle:
    """A running turn of a shared claude session whose steers are answered ``injected``."""
    rt = _claude_runtime(_Plane({"sessionId": sid, "modes": {"currentModeId": "default"}}))
    handle = await rt.create_session(cwd=str(tmp_path), agent="kirocrew")
    rt._initialize_result = {"_meta": {"steering": {"supported": True}}}
    rt._session_harness_states[sid]._agent_version = "0.107.0"

    async def answer(
        method: str, params: dict, on_registered: Any = None, on_answered: Any = None
    ) -> Any:
        # The reader's order: the future is registered, resolved, then the
        # answer-read hook runs before any later frame is read.
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        if on_registered is not None:
            on_registered(fut)
        fut.set_result({"outcome": "injected"})
        if on_answered is not None:
            on_answered()
        return fut

    rt.send_request_for_answer = answer  # type: ignore[method-assign]
    handle._turn_done.clear()
    handle._prompt_written = True
    return handle


async def _steer(handle: AcpSessionHandle, text: str) -> None:
    """Steer, then let the turn's dispatch loop prove the answer read."""
    assert await handle.steer(text) is True
    handle._steers_proven.extend(handle._take_injected_steers(can_settle=True))


def _read(handle: AcpSessionHandle, *frames: JsonRpcMessage) -> None:
    """Read what the session queue holds (the answer-read marker), then *frames*,
    in that order, as the dispatch loop reads them."""
    from kiro_crew.acp.types import STEERING_ANSWER_READ, claude_steer_runs

    while not handle._queue.empty():
        marker = handle._queue.get_nowait()
        assert marker is not None and marker.method == STEERING_ANSWER_READ
        claude_steer_runs(handle).answer_read(marker.params["token"])
    for frame in frames:
        handle._handle_update(frame)


def test_a_steer_the_model_answered_before_a_stop_is_reported_consumed(tmp_path):
    async def scenario() -> list[str]:
        handle = await _shared_claude(tmp_path, "s-21")
        await _steer(handle, "use the staging config")
        _read(handle, _cycle_result("s-21"), _answer_text("s-21"))
        handle._cancelled = True  # what cancel() sets
        released = handle._release_proven_steers("cancelled", None)
        handle._turn_done.set()
        await handle._runtime.terminate_session("s-21")
        return released

    assert asyncio.run(scenario()) == [wrap_user_message("use the staging config")]


@pytest.mark.parametrize(
    "frames",
    [
        pytest.param((), id="nothing-after-the-answer"),
        pytest.param(("answer",), id="output-before-any-cycle-result"),
        pytest.param(("result",), id="cycle-result-only"),
    ],
)
def test_a_stop_before_a_cycle_started_on_the_steer_reports_nothing(tmp_path, frames):
    async def scenario() -> list[str]:
        handle = await _shared_claude(tmp_path, "s-22")
        await _steer(handle, "use the staging config")
        made = {"answer": _answer_text("s-22"), "result": _cycle_result("s-22")}
        _read(handle, *(made[f] for f in frames))
        handle._cancelled = True
        released = handle._release_proven_steers("cancelled", None)
        handle._turn_done.set()
        await handle._runtime.terminate_session("s-22")
        return released

    assert asyncio.run(scenario()) == []


@pytest.mark.parametrize("stamped", [False, True], ids=["other-session", "agent-stamped"])
def test_a_child_frame_does_not_start_a_cycle_on_the_steer(tmp_path, stamped):
    """Output of another session on the shared process, or a call on this session
    stamped with an Agent call (a native sub-agent's), is not this turn's cycle."""

    async def scenario() -> list[str]:
        handle = await _shared_claude(tmp_path, "s-23")
        await _steer(handle, "use the staging config")
        child = _answer_text("s-other")
        if stamped:
            child = _update(
                "s-23",
                {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "child-tc",
                    "title": "Read",
                    "kind": "read",
                    "status": "in_progress",
                    "_meta": {"claudeCode": {"parentToolUseId": "toolu_agent"}},
                },
            )
        _read(handle, _cycle_result("s-23"), child)
        handle._cancelled = True
        released = handle._release_proven_steers("cancelled", None)
        handle._turn_done.set()
        await handle._runtime.terminate_session("s-23")
        return released

    assert asyncio.run(scenario()) == []


@pytest.mark.parametrize("reason", ["refusal", "max_tokens"])
def test_other_unclean_endings_report_only_the_steer_a_cycle_ran(tmp_path, reason):
    """Claude has the first one in its conversation; the second may still be queued."""

    async def scenario() -> list[str]:
        handle = await _shared_claude(tmp_path, "s-24")
        await _steer(handle, "keep going")
        _read(handle, _cycle_result("s-24"), _answer_text("s-24"))
        await _steer(handle, "and then stop")
        released = handle._release_proven_steers(reason, None)
        handle._turn_done.set()
        await handle._runtime.terminate_session("s-24")
        return released

    assert asyncio.run(scenario()) == [wrap_user_message("keep going")]


def test_a_stop_before_dispatch_proves_the_steer_still_reports_it(tmp_path):
    """A Stop that lands while the burst is still buffered: the dispatch loop never
    reached an empty queue, so the steer is accepted but not proven. The tracker's
    frame order alone shows it ran."""

    async def scenario() -> list[str]:
        handle = await _shared_claude(tmp_path, "s-27")
        assert await handle.steer("use the staging config") is True
        _read(handle, _cycle_result("s-27"), _answer_text("s-27"))
        assert handle._steers_proven == []
        handle._cancelled = True
        released = handle._release_proven_steers("cancelled", None)
        handle._turn_done.set()
        await handle._runtime.terminate_session("s-27")
        return released

    assert asyncio.run(scenario()) == [wrap_user_message("use the staging config")]


def test_a_cancelled_stop_reason_alone_reports_the_steer_the_model_answered(tmp_path):
    async def scenario() -> list[str]:
        handle = await _shared_claude(tmp_path, "s-25")
        await _steer(handle, "use the staging config")
        _read(handle, _cycle_result("s-25"), _answer_text("s-25"))
        released = handle._release_proven_steers("cancelled", None)
        handle._turn_done.set()
        await handle._runtime.terminate_session("s-25")
        return released

    assert asyncio.run(scenario()) == [wrap_user_message("use the staging config")]


def test_an_answer_read_after_its_turn_ended_queues_no_marker(tmp_path):
    """The next turn would read a marker queued for an ended turn as a stale frame."""

    async def scenario() -> int:
        handle = await _shared_claude(tmp_path, "s-26")
        rt = handle._runtime
        hooks: list[Any] = []
        real = rt.send_request_for_answer

        async def keep_hook(
            method: str, params: dict, on_registered: Any = None, on_answered: Any = None
        ) -> Any:
            hooks.append(on_answered)
            return await real(method, params, on_registered=on_registered)

        rt.send_request_for_answer = keep_hook  # type: ignore[method-assign]
        assert await handle.steer("late") is True
        handle._turn_done.set()
        hooks[0]()
        depth = handle._queue.qsize()
        await rt.terminate_session("s-26")
        return depth

    assert asyncio.run(scenario()) == 0


def test_a_codex_session_still_reports_nothing_on_a_stop():
    """codex drops what a cancelled turn had not read, and nothing here tells the
    two apart, so a codex steer is still queued after a Stop."""
    from test_codex_steering_request import _handle, _Runtime

    async def scenario() -> list[str]:
        rt = _Runtime()
        rt.answer.set_result({"outcome": "injected"})
        handle = _handle(rt)
        assert await handle.steer("hello") is True
        handle._steers_proven.extend(handle._take_injected_steers(can_settle=True))
        _read(handle, _cycle_result("sess-1"), _answer_text("sess-1"))
        handle._cancelled = True
        return handle._release_proven_steers("cancelled", None)

    assert asyncio.run(scenario()) == []


def test_a_burst_read_through_the_real_reader_and_dispatch_reports_the_steer_consumed():
    """The order the review found: the answer, the cycle result and the steered
    cycle's text land in one read, so the reader resolves the answer and queues both
    frames before the dispatch loop runs. The answer-read marker keeps the answer's
    place, and a Stop then reports the steer consumed."""
    from types import SimpleNamespace

    from test_codex_steering_request import (
        _runtime_with_fake_process,
        _until_pending,
        _until_routed,
    )

    from kiro_crew.acp.steering_wire import claude_steer_runs
    from kiro_crew.acp.types import ACP_BACKEND_CLAUDE
    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until

    async def scenario() -> tuple[list[str], list[str]]:
        rt, reader, _proc = _runtime_with_fake_process()
        rt._acp_backend = ACP_BACKEND_CLAUDE
        rt._initialize_result = {"_meta": {"steering": {"supported": True}}}
        rt._session_harness_states["sA"] = SimpleNamespace(_steering_adapter_floor_met=lambda: True)
        queue: asyncio.Queue = asyncio.Queue()
        rt._session_queues["sA"] = queue
        handle = AcpSessionHandle("sA", queue, rt)
        task = asyncio.ensure_future(rt._reader_loop())
        kinds: list[str] = []
        consumed: list[str] = []
        try:

            async def drive() -> None:
                async for ev in handle.prompt("count", timeout=FALLBACK_TIMEOUT_SECS):
                    kinds.append(ev.kind)
                    if ev.kind == "steer_consumed":
                        consumed.append(ev.text or "")

            driver = asyncio.ensure_future(drive())
            await _until_routed(rt)
            (prompt_id,) = rt._routed_requests
            steer = asyncio.ensure_future(handle.steer("use the staging config"))
            await _until_pending(rt)
            (steer_id,) = rt._pending_requests
            burst = [
                {"jsonrpc": "2.0", "id": steer_id, "result": {"outcome": "injected"}},
                {"jsonrpc": "2.0", **_cycle_result("sA").__dict__},
                {"jsonrpc": "2.0", **_answer_text("sA").__dict__},
            ]
            for frame in burst[1:]:
                for key in ("id", "result", "error", "fanout_no_owner"):
                    frame.pop(key, None)
            reader.feed_data(("\n".join(json.dumps(f) for f in burst) + "\n").encode())
            assert await await_until(steer, what="the steer settling") is True
            # The text is held with its receipt until the turn's next event.
            await async_wait_until(lambda: claude_steer_runs(handle).proof_text_id)
            handle._cancelled = True  # what cancel() sets
            terminal = {"jsonrpc": "2.0", "id": prompt_id, "result": {"stopReason": "cancelled"}}
            reader.feed_data((json.dumps(terminal) + "\n").encode())
            await await_until(driver, what="the turn ending")
        finally:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        return kinds, consumed

    kinds, consumed = asyncio.run(scenario())
    assert consumed == [wrap_user_message("use the staging config")]
