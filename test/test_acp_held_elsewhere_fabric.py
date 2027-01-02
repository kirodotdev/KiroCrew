"""A prompt KAS refuses because another engine process holds the session.

KAS refuses it before it stores the message or asks a model. With the runtime fabric on
the refusal is an error of its own, and a session that another engine of this gateway
holds is closed there first. The frames are the ones KAS answers; the engines are real
``AcpRuntime`` objects on fake processes that record the verbs, in the fabric's own
ownership table. The turn's side is ``test_chat_held_elsewhere_fabric.py``.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _make_runtime

import kiro_crew.runtime_ownership as ro
from kiro_crew.acp import abandoned_load_fabric, held_elsewhere_fabric
from kiro_crew.acp.client import AcpError
from kiro_crew.acp.runtime import AcpSessionHandle
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    METHOD_SESSION_CLOSE,
    JsonRpcMessage,
)
from kiro_crew.llm_helpers import (
    acp_error_is_connection_failure,
    acp_error_is_pipe_death,
    acp_error_is_server_error,
    acp_error_is_session_not_found,
    acp_error_is_throttle,
    acp_error_is_transient,
    is_prompt_busy,
)
from kiro_crew.taskq.dependency import KIND_DEPENDENCY_UNAVAILABLE, classify_exception
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

fabric = pytest.mark.usefixtures("runtime_fabric_on")

SID = "sess-held-1"
KEY = "dashboard:abc"
#: The engine in the sandbox: a child of the process the ownership table knows.
HOLDER_PID = UNALLOCATABLE_PID + 900
_WHERE = "which owns its execution. Close the session there to drive it from here."


def _refusal(where: str = f", node (pid {HOLDER_PID})", **changed: Any) -> dict[str, Any]:
    return {
        "code": -32000,
        "message": f"This session is loaded in another program{where}, {_WHERE}",
        "data": {"errorType": "SessionHeldElsewhereError", "retryErrorType": "CLIENT_ERROR"},
        **changed,
    }


class _Engines:
    """The engines of one gateway. ``chat`` is the one the refused prompt went to."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._monkeypatch = monkeypatch
        self.sent: list[tuple[int, str, str]] = []
        self.answers_close = True
        #: Unset, an engine keeps a close waiting for its answer.
        self.close_ends = asyncio.Event()
        self.close_ends.set()
        #: Each process's parents; a pid that is not here has ended.
        self.parents: dict[int, list[int]] = {}
        monkeypatch.setattr(held_elsewhere_fabric, "process_ancestry", self._ancestry)
        self.chat = self.engine(1)

    def _ancestry(self, pid: int) -> list[int]:
        if pid not in self.parents:
            raise OSError("no such process")
        return [pid, *self.parents[pid]]

    def engine(self, nth: int, backend: str = ACP_BACKEND_KAS) -> Any:
        runtime, _, _ = _make_runtime()
        runtime._acp_backend = backend
        runtime._process.pid = runtime._pid = pid = UNALLOCATABLE_PID + nth
        self.parents[pid] = [UNALLOCATABLE_PID, 1]

        async def send(method: str, params: dict, timeout: float | None = None) -> dict:
            self.sent.append((pid, method, params["sessionId"]))
            if method == METHOD_SESSION_CLOSE:
                await asyncio.wait_for(self.close_ends.wait(), FALLBACK_TIMEOUT_SECS)
                if not self.answers_close:
                    raise asyncio.TimeoutError
            return {}

        self._monkeypatch.setattr(runtime, "_send_and_await", send)
        return runtime

    async def own(self, runtime: Any, key: str) -> None:
        async def spawn() -> Any:
            return runtime

        # A key of its own, so no start joins another's engine.
        got = await ro.table().acquire(runtime.pid, key, spawn, cap=64)
        ro.table().mark_started(got.lease)

    def holds(self, runtime: Any) -> None:
        """*runtime* is the sandbox process around the engine the refusal names."""
        self.parents[HOLDER_PID] = [runtime.pid, UNALLOCATABLE_PID, 1]

    async def closes_end(self) -> None:
        """The closes run beside the turn that asked for them."""
        self.close_ends.set()
        if closes := set(abandoned_load_fabric._CLOSING.values()):
            await asyncio.wait(closes, timeout=FALLBACK_TIMEOUT_SECS)
        assert not abandoned_load_fabric._CLOSING


@pytest.fixture
def engines(monkeypatch):
    ro._reset_for_tests()
    yield _Engines(monkeypatch)
    ro._reset_for_tests()


def _chat_session(engines: _Engines) -> AcpSessionHandle:
    handle = AcpSessionHandle(SID, asyncio.Queue(), engines.chat)
    handle._session_key = KEY
    return handle


async def _prompt(
    engines: _Engines,
    error: dict[str, Any],
    *frames: dict[str, Any],
    session: AcpSessionHandle | None = None,
) -> AcpError:
    """What the turn raises when the engine answers its prompt with *error*."""
    handle = session or _chat_session(engines)
    handle._prompt_starts += 1
    for frame in frames:
        handle._queue.put_nowait(JsonRpcMessage(method="session/update", params=frame))
    handle._queue.put_nowait(JsonRpcMessage(id=7, error=error))
    with pytest.raises(AcpError) as raised:
        async for _ in handle._dispatch_events(7, timeout=FALLBACK_TIMEOUT_SECS):
            pass
    return raised.value


@fabric
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "where, holder",
    [
        (f", node (pid {HOLDER_PID})", f" (node, pid {HOLDER_PID})"),
        (
            f", My Editor, v2 (beta) (pid {HOLDER_PID})",
            f" (My Editor, v2 (beta), pid {HOLDER_PID})",
        ),
        (f" (pid {HOLDER_PID})", f" (pid {HOLDER_PID})"),
        ("", ""),
    ],
)
async def test_the_refusal_names_who_holds_the_chat(engines, where, holder) -> None:
    exc = await _prompt(engines, _refusal(where))

    assert exc.held_elsewhere is True
    assert exc.holder == holder
    assert f"open in another program{holder}, " in str(exc)
    # Written for a person, and the engine's own frame stays in the log.
    assert exc.user_worded is True
    assert "SessionHeldElsewhereError" in exc.raw_detail
    assert exc.code == -32000


@fabric
@pytest.mark.asyncio
async def test_the_same_message_may_go_again_and_no_other_recovery_takes_it(engines) -> None:
    exc = await _prompt(engines, _refusal())

    assert acp_error_is_transient(exc) and acp_error_is_connection_failure(exc)
    assert not acp_error_is_throttle(exc) and not acp_error_is_server_error(exc)
    assert not is_prompt_busy(exc) and not acp_error_is_pipe_death(exc)
    assert not acp_error_is_session_not_found(exc)
    assert exc.auth_required is False and exc.session_unknown is False


@fabric
@pytest.mark.asyncio
async def test_work_that_waits_for_it_waits_for_this_session_only(engines) -> None:
    """The provider's shared schedule would hold every other session's retry with it."""
    signal = classify_exception(await _prompt(engines, _refusal()))

    assert signal is not None and signal.kind == KIND_DEPENDENCY_UNAVAILABLE
    assert signal.dependency_scope == f"session:{SID}"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        # Another session of a workflow, which closing this one would not free.
        _refusal(message=f"A session of this workflow is loaded in another program, {_WHERE}"),
        _refusal(data={"errorType": "SomethingElse"}),
        _refusal(data=None),
        _refusal(message="The session could not be written."),
    ],
    ids=["workflow", "other-type", "no-type", "other-text"],
)
@fabric
async def test_any_other_frame_stays_mains_error(engines, error) -> None:
    await engines.own(holder := engines.engine(2), "dashboard:neighbour")
    engines.holds(holder)

    exc = await _prompt(engines, error)

    assert not hasattr(exc, "held_elsewhere")
    assert engines.sent == []


@fabric
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "shown",
    [
        {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "hi"}},
        {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "hm"}},
        {"sessionUpdate": "tool_call", "toolCallId": "call-1", "title": "ls", "kind": "execute"},
    ],
    ids=["text", "thinking", "tool"],
)
async def test_a_refusal_after_output_is_not_one_of_this_prompt(engines, shown) -> None:
    """The prompt was taken, so sending it again would run it twice."""
    exc = await _prompt(engines, _refusal(), {"sessionId": SID, "update": shown})

    assert not hasattr(exc, "held_elsewhere")


@fabric
@pytest.mark.asyncio
async def test_another_harness_keeps_its_own_error(engines) -> None:
    engines.chat = engines.engine(3, ACP_BACKEND_KIRO)

    assert not hasattr(await _prompt(engines, _refusal()), "held_elsewhere")


@pytest.mark.asyncio
async def test_with_the_switch_off_it_is_mains_error(engines, runtime_fabric_off) -> None:
    exc = await _prompt(engines, _refusal())

    assert not hasattr(exc, "held_elsewhere")
    assert "This session is loaded in another program" in str(exc)
    assert engines.sent == []


@fabric
@pytest.mark.asyncio
async def test_our_own_engine_closes_the_session_it_holds(engines) -> None:
    """``session/close`` keeps the record; the chat's own engine keeps its session."""
    await engines.own(engines.chat, KEY)
    await engines.own(holder := engines.engine(2), "dashboard:neighbour")
    await engines.own(engines.engine(3), "dashboard:third")
    engines.holds(holder)

    exc = await _prompt(engines, _refusal())
    await engines.closes_end()

    assert exc.held_elsewhere is exc.closing is True
    assert engines.sent == [(holder.pid, METHOD_SESSION_CLOSE, SID)]
    assert ro.table().resident_engines(KEY) == []


@fabric
@pytest.mark.asyncio
async def test_the_turn_does_not_wait_for_that_close(engines) -> None:
    """A Stop in the turn would time out on it, and cost the chat its session and the
    neighbour its engine. A load of the session there does wait: the close would end it."""
    await engines.own(holder := engines.engine(2), "dashboard:neighbour")
    engines.holds(holder)
    engines.close_ends.clear()

    exc = await asyncio.wait_for(_prompt(engines, _refusal()), FALLBACK_TIMEOUT_SECS)
    load = asyncio.create_task(abandoned_load_fabric.wait_closed(holder, SID))
    await asyncio.sleep(0)

    assert exc.closing is True and not load.done()
    await engines.closes_end()
    await asyncio.wait_for(load, FALLBACK_TIMEOUT_SECS)


@fabric
@pytest.mark.asyncio
async def test_a_hold_that_outlives_the_close_is_another_programs(engines) -> None:
    """A program that engine started is below it too, and no close there ends its hold."""
    await engines.own(holder := engines.engine(2), "dashboard:neighbour")
    engines.holds(holder)
    session = _chat_session(engines)

    told = []
    for _send in range(3):
        told.append((await _prompt(engines, _refusal(), session=session)).closing)
        await engines.closes_end()

    # Asked again after that, for an engine that only answered late.
    assert told == [True, False, True]
    assert engines.sent == [(holder.pid, METHOD_SESSION_CLOSE, SID)] * 2


@fabric
@pytest.mark.asyncio
async def test_a_hold_after_a_prompt_that_was_taken_is_asked_about_anew(engines) -> None:
    await engines.own(holder := engines.engine(2), "dashboard:neighbour")
    engines.holds(holder)
    session = _chat_session(engines)

    assert (await _prompt(engines, _refusal(), session=session)).closing is True
    await engines.closes_end()
    session._prompt_starts += 1  # the prompt its engine took
    assert (await _prompt(engines, _refusal(), session=session)).closing is True
    await engines.closes_end()


@fabric
@pytest.mark.asyncio
async def test_another_engine_of_ours_that_took_it_over_is_asked_too(engines) -> None:
    await engines.own(first := engines.engine(2), "dashboard:neighbour")
    await engines.own(second := engines.engine(3), "dashboard:third")
    session = _chat_session(engines)

    told = []
    for engine, pid in ((first, HOLDER_PID), (second, HOLDER_PID + 1)):
        engines.parents[pid] = [engine.pid, UNALLOCATABLE_PID, 1]
        told.append((await _prompt(engines, _refusal(f" (pid {pid})"), session=session)).closing)
        await engines.closes_end()

    assert told == [True, True]
    assert [pid for pid, *_ in engines.sent] == [first.pid, second.pid]


@fabric
@pytest.mark.asyncio
async def test_a_slow_close_is_one_close_and_no_other_programs_hold(engines) -> None:
    """An engine busy with its other chats may take longer than the ladder's first waits."""
    await engines.own(holder := engines.engine(2), "dashboard:neighbour")
    engines.holds(holder)
    engines.close_ends.clear()
    session = _chat_session(engines)

    told = []
    for _send in range(3):
        told.append((await _prompt(engines, _refusal(), session=session)).closing)
        await asyncio.sleep(0)
    await engines.closes_end()

    assert told == [True, True, True]
    assert engines.sent == [(holder.pid, METHOD_SESSION_CLOSE, SID)]


@fabric
@pytest.mark.asyncio
async def test_a_turn_that_runs_there_is_not_cut_off(engines) -> None:
    await engines.own(holder := engines.engine(2), "dashboard:neighbour")
    engines.holds(holder)
    holder._turn_active_sessions.add(SID)
    session = _chat_session(engines)

    exc = await _prompt(engines, _refusal(), session=session)

    assert exc.held_elsewhere is True and exc.closing is False
    assert engines.sent == []

    # It ended, so the next refusal asks.
    holder._turn_active_sessions.clear()
    assert (await _prompt(engines, _refusal(), session=session)).closing is True
    await engines.closes_end()
    assert engines.sent == [(holder.pid, METHOD_SESSION_CLOSE, SID)]


@fabric
@pytest.mark.asyncio
async def test_the_chats_own_engine_is_never_asked_to_close_it(engines) -> None:
    """A program the chat's own engine started is below it, and so is its pid."""
    await engines.own(engines.chat, KEY)
    engines.holds(engines.chat)

    exc = await _prompt(engines, _refusal())

    assert exc.held_elsewhere is True and exc.closing is False
    assert engines.sent == []


@fabric
@pytest.mark.asyncio
@pytest.mark.parametrize("ended", [True, False], ids=["ended", "not-ours"])
async def test_a_program_that_is_not_ours_is_left_alone(engines, ended) -> None:
    await engines.own(engines.engine(2), "dashboard:neighbour")
    if not ended:
        engines.parents[HOLDER_PID] = [UNALLOCATABLE_PID + 500, 1]

    exc = await _prompt(engines, _refusal())

    assert exc.held_elsewhere is True and exc.closing is False
    assert engines.sent == []


@fabric
@pytest.mark.asyncio
async def test_a_close_our_engine_did_not_answer_sends_the_next_start_back_to_it(engines) -> None:
    """It may still hold the session, and then no other engine can run it."""
    await engines.own(engines.chat, KEY)
    await engines.own(holder := engines.engine(2), "dashboard:neighbour")
    engines.holds(holder)
    engines.answers_close = False

    exc = await _prompt(engines, _refusal())
    await engines.closes_end()

    assert exc.held_elsewhere is True
    assert ro.table().resident_engines(KEY) == [holder]
