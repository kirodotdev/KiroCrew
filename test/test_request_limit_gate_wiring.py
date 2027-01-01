"""Where Kiro's request limit gate meets the rest of the gateway.

``test_request_limit_gate.py`` covers the gate's own rules. These tests cover the
places that feed it and read it: the error frame that reports a throttle, the
dependency scope a per-user throttle parks on, Stop while a prompt waits, the
session handle's prompt, and the chat row a held turn shows.
"""

from __future__ import annotations

import asyncio
import math
import random
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.acp import request_limit_gate as rlg
from kiro_crew.acp.client import AcpError
from kiro_crew.acp.transport_errors import _raise_acp_error
from kiro_crew.testing.wait import async_wait_until, await_until

# The frame this host's gateway log recorded for the limit (request id changed).
_LIVE_FRAME = {
    "code": -32000,
    "message": (
        "You're sending requests faster than your rate limit allows. Wait a moment "
        "before trying again, or run fewer sessions at the same time. "
        "(Request ID: 00000000-0000-4000-8000-000000000000)"
    ),
    "data": {
        "errorType": "ClientThrottleError",
        "retryErrorType": "THROTTLING",
        "requestId": "00000000-0000-4000-8000-000000000000",
    },
}
# A model's own capacity throttle: not the per-user limit.
_MODEL_FRAME = {
    "code": -32000,
    "message": "claude-opus-5.5 is experiencing high traffic. Try again, or select another model.",
    "data": {"errorType": "ModelThrottleError", "retryErrorType": "THROTTLING"},
}


class _Clock:
    def __init__(self) -> None:
        self.t = 5000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def gate(monkeypatch):
    # A gate that is on, whatever config this process reads.
    monkeypatch.setattr(rlg, "gate_enabled", lambda: True)
    clock = _Clock()
    installed = rlg.install(
        rlg.RequestLimitGate(
            clock=clock, wall=lambda: clock.t, rng=random.Random(3), enabled=lambda: True
        )
    )
    installed.test_clock = clock  # type: ignore[attr-defined]
    try:
        yield installed
    finally:
        rlg.uninstall()


def _raised(frame: dict, backend: str = "kas") -> AcpError:
    with pytest.raises(AcpError) as info:
        _raise_acp_error(frame, None, backend=backend)
    return info.value


def test_the_live_frame_reports_one_throttle(gate):
    err = _raised(_LIVE_FRAME)
    assert err.user_rate_limit is True and err.throttle is True
    assert gate.throttles_total == 1 and gate.cool_remaining() > 0


@pytest.mark.parametrize("backend", ["kas", ""])
def test_a_kiro_backend_s_per_user_throttle_is_paced(gate, backend):
    err = _raised(_LIVE_FRAME, backend=backend)
    assert err.user_rate_limit_gated is True and rlg.paces(err)
    assert gate.throttles_total == 1


@pytest.mark.parametrize("backend", ["claude", "codex"])
def test_another_harness_reporting_the_frame_does_not_cool_kiro(gate, backend):
    """The frame still reads as the per-user limit, as on main, but only a gated
    backend feeds the gate and gets its pacing, so that chat keeps its own ladder."""
    err = _raised(_LIVE_FRAME, backend=backend)
    assert err.user_rate_limit is True and err.throttle is True
    assert err.user_rate_limit_gated is False and not rlg.paces(err)
    assert gate.throttles_total == 0 and gate.cool_remaining() == 0


def test_a_model_throttle_is_not_reported(gate):
    err = _raised(_MODEL_FRAME)
    assert err.throttle is True and err.user_rate_limit is False
    assert gate.throttles_total == 0 and gate.cool_remaining() == 0


def test_with_no_gate_the_frame_reads_as_before():
    rlg.uninstall()
    err = _raised(_LIVE_FRAME)
    assert err.user_rate_limit is True and rlg.snapshot() is None


def test_a_per_user_throttle_parks_on_one_scope_until_the_gate_opens(gate, monkeypatch):
    from kiro_crew.taskq.adapters import acp_provider

    monkeypatch.setattr(rlg, "gate_enabled", lambda: True)
    err = _raised(_LIVE_FRAME)
    err.model = "claude-opus-5.5"
    signal = acp_provider.classify(err, "provider:acp")
    assert signal is not None
    assert signal.dependency_scope == acp_provider.SCOPE_USER_RATE == "provider:kiro-user"
    assert signal.retry_at == pytest.approx(gate.cool_until_wall())


def test_a_retry_after_in_the_frame_sets_the_cool_down_and_the_parked_wake(gate, monkeypatch):
    from kiro_crew.taskq.adapters import acp_provider

    monkeypatch.setattr(rlg, "gate_enabled", lambda: True)
    frame = {**_LIVE_FRAME, "message": f"{_LIVE_FRAME['message']} retry-after: 300"}
    err = _raised(frame)
    assert gate.cool_remaining() == 300.0
    signal = acp_provider.classify(err, "provider:acp")
    assert signal is not None and signal.retry_at == pytest.approx(gate.cool_until_wall())


def test_another_backend_s_per_user_throttle_keeps_its_own_scope(gate, monkeypatch):
    from kiro_crew.taskq.adapters import acp_provider

    monkeypatch.setattr(rlg, "gate_enabled", lambda: True)
    err = _raised(_LIVE_FRAME, backend="claude")
    err.model = "claude-opus-5.5"
    signal = acp_provider.classify(err, "")
    assert signal is not None and signal.dependency_scope == "provider:claude-opus-5.5"


def test_with_the_gate_off_a_per_user_throttle_keeps_the_scope_main_gives_it(gate, monkeypatch):
    from kiro_crew.taskq.adapters import acp_provider

    monkeypatch.setattr(rlg, "gate_enabled", lambda: False)
    err = _raised(_LIVE_FRAME)
    err.model = "claude-opus-5.5"
    hinted = acp_provider.classify(err, "provider:acp")
    unhinted = acp_provider.classify(err, "")
    assert hinted is not None and hinted.dependency_scope == "provider:acp"
    assert unhinted is not None and unhinted.dependency_scope == "provider:claude-opus-5.5"
    assert rlg.cool_until_wall() is None  # so no retry_at is moved to a cool-down end


def test_a_model_throttle_keeps_its_model_scope(gate):
    from kiro_crew.taskq.adapters import acp_provider

    err = _raised(_MODEL_FRAME)
    err.model = "claude-opus-5.5"
    signal = acp_provider.classify(err, "")
    assert signal is not None and signal.dependency_scope == "provider:claude-opus-5.5"


@pytest.mark.asyncio
async def test_stop_ends_a_wait_and_the_provider_reports_an_ack(gate):
    from kiro_crew.acp.session_provider import AcpSessionProvider

    gate.note_throttle()
    handle = SimpleNamespace(is_turn_active=False)
    task = asyncio.create_task(gate.admit(handle, "kas"))
    await asyncio.sleep(0)
    untracked: list[float] = []

    async def cancel_untracked_turn(*, wait_ack_timeout: float = 0.0) -> str:
        untracked.append(wait_ack_timeout)
        return "no_turn"

    provider: Any = SimpleNamespace(_handle=handle, cancel_untracked_turn=cancel_untracked_turn)
    assert await AcpSessionProvider.cancel(provider) == "acked"
    ticket = await await_until(task, what="the wait ends")
    assert ticket.aborted and gate.in_flight == 0 and untracked == []
    # Nothing waits now, and no turn runs: the next Stop takes the no-turn path.
    assert await AcpSessionProvider.cancel(provider) == "no_turn" and untracked == [0.0]


@pytest.mark.asyncio
async def test_the_direct_provider_ends_its_clients_wait(gate):
    from kiro_crew.providers import acp_turns

    gate.note_throttle()
    client = SimpleNamespace(has_active_turn=lambda: False)
    task = asyncio.create_task(gate.admit(client, ""))
    await asyncio.sleep(0)
    assert await acp_turns.cancel(SimpleNamespace(_client=client)) == "acked"
    assert (await await_until(task, what="the wait ends")).aborted


class _Handle:
    """Just what ``session_handle_turn.prompt`` reads before its turn starts."""

    def __init__(self, events: list[Any]) -> None:
        self._runtime = SimpleNamespace(acp_backend="kas", supports_image_prompt=False)
        self._session_id = "sess-test"
        self._events = events
        self.turns = 0
        self.in_flight_seen: list[int] = []

    def _kas_compact_request(self, message: str) -> bool:
        return False

    def _run_turn(self, build, timeout, *, sign_in_ask="", prompt_gate=None, own_words=""):
        handle = self

        async def turn():
            handle.turns += 1
            current = rlg.snapshot()
            handle.in_flight_seen.append(current["in_flight"] if current else -1)
            for event in handle._events:
                yield event

        return turn()


@pytest.mark.asyncio
async def test_the_handle_prompt_holds_counts_and_releases(gate, monkeypatch):
    from kiro_crew.acp import session_handle_turn
    from kiro_crew.acp.types import EVENT_COMPLETE, STOP_REASON_END_TURN, AcpEvent

    async def no_hold(*_a, **_k):
        return None

    monkeypatch.setattr(session_handle_turn, "hold_untold_first_turn", no_hold)
    handle = _Handle([AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)])
    events = [e async for e in session_handle_turn.prompt(handle, "hi")]
    assert handle.turns == 1 and handle.in_flight_seen == [1]
    assert [e.stop_reason for e in events] == [STOP_REASON_END_TURN]
    assert gate.in_flight == 0


@pytest.mark.asyncio
async def test_a_stopped_wait_sends_nothing_and_ends_cancelled(gate, monkeypatch):
    from kiro_crew.acp import session_handle_turn
    from kiro_crew.acp.types import STOP_REASON_CANCELLED

    async def no_hold(*_a, **_k):
        return None

    monkeypatch.setattr(session_handle_turn, "hold_untold_first_turn", no_hold)
    gate.note_throttle()
    handle = _Handle([])

    async def run() -> list[Any]:
        return [e async for e in session_handle_turn.prompt(handle, "hi")]

    task = asyncio.create_task(run())
    for _ in range(5):
        await asyncio.sleep(0)
    assert gate.abort(handle) is True
    events = await await_until(task, what="the wait ends")
    assert handle.turns == 0
    assert [e.stop_reason for e in events] == [STOP_REASON_CANCELLED]
    # Crew's own word, not the engine's: no model served this prompt.
    assert [e.synthetic_completion for e in events] == [True]
    assert gate.in_flight == 0


@pytest.mark.asyncio
async def test_approve_for_me_is_settled_after_the_wait(gate, monkeypatch):
    """A grant changed while the prompt waits counts for that prompt."""
    from kiro_crew.acp import session_handle_turn

    async def no_hold(*_a, **_k):
        return None

    settled: list[Any] = []

    async def settle(handle):
        settled.append(handle)
        raise RuntimeError("settle failed")

    monkeypatch.setattr(session_handle_turn, "hold_untold_first_turn", no_hold)
    monkeypatch.setattr(session_handle_turn.kas_approve_for_me, "settle", settle)
    gate.note_throttle()
    handle = _Handle([])

    async def run() -> list[Any]:
        return [e async for e in session_handle_turn.prompt(handle, "hi")]

    task = asyncio.create_task(run())
    await async_wait_until(lambda: gate.is_waiting(handle) or task.done())
    assert settled == []
    gate.test_clock.t = gate.cool_until + 0.1
    gate.poke()
    with pytest.raises(RuntimeError, match="settle failed"):
        await await_until(task, what="the prompt ends")
    assert settled == [handle] and handle.turns == 0
    assert gate.in_flight == 0, "the ticket goes back when the prompt fails before its turn"


@pytest.mark.asyncio
async def test_a_stopped_wait_on_the_direct_client_sends_nothing(gate, monkeypatch):
    from kiro_crew.acp import client as acp_client
    from kiro_crew.acp import client_turn
    from kiro_crew.acp.types import STOP_REASON_CANCELLED

    # The real send_message and stream_events read the prompt timeout first, so a
    # turn that got past the gate records a call here. Without the gate the turn
    # opens at once and the waits below never start. The patch goes through the
    # facade, which mirrors it to every owner that binds the name.
    opened: list[float | None] = []

    async def prompt_timeout(timeout: float | None) -> float:
        opened.append(timeout)
        return 1.0

    monkeypatch.setattr(acp_client, "_effective_prompt_timeout_async", prompt_timeout)

    async def collect() -> list[Any]:
        return [e async for e in client_turn.stream_events(client, "hi")]

    gate.note_throttle()
    client: Any = SimpleNamespace(backend="kas")
    reply = asyncio.create_task(client_turn.send_message(client, "hi"))
    await async_wait_until(lambda: gate.is_waiting(client) or reply.done())
    assert gate.abort(client) is True
    assert await await_until(reply, what="the send's wait ends") == ""
    events = asyncio.create_task(collect())
    await async_wait_until(lambda: gate.is_waiting(client) or events.done())
    assert gate.abort(client) is True
    ended = await await_until(events, what="the stream's wait ends")
    assert [e.stop_reason for e in ended] == [STOP_REASON_CANCELLED]
    assert [e.synthetic_completion for e in ended] == [True]
    assert opened == [] and gate.in_flight == 0


@pytest.mark.asyncio
async def test_a_gated_stream_holds_its_ticket_until_it_closes(gate):
    from kiro_crew.acp.request_limit_admission import gated_send, gated_stream

    held: list[int] = []

    @gated_send
    async def send(self, message):
        held.append(gate.in_flight)
        return message

    @gated_stream
    async def stream(self, message):
        try:
            yield "first"
            yield "second"
        finally:
            held.append(gate.in_flight)

    client = SimpleNamespace(backend="kas")
    assert await send(client, "hi") == "hi"
    events = stream(client, "hi")
    assert await events.__anext__() == "first"
    await events.aclose()
    assert held == [1, 1] and gate.in_flight == 0


@pytest.mark.asyncio
@pytest.mark.usefixtures("close_subagent_managers")
async def test_a_sub_agent_held_at_the_gate_is_not_flagged_stalled(gate):
    import time
    from unittest.mock import AsyncMock, MagicMock, patch

    from subagent_helpers import _mock_ctx_builder_auto_spawn, _mock_sessions

    from kiro_crew.execution_context import execution_for_store
    from kiro_crew.subagent import SubagentInfo, SubagentManager

    sessions = _mock_sessions()
    provider = sessions.get_or_create.return_value[0]

    async def held_stream(*_a: object, **_k: object):
        ticket = await rlg.admit(provider, "kas")
        ticket.release()
        return
        yield  # noqa: unreachable - makes this an async generator

    provider.stream = MagicMock(side_effect=lambda *a, **k: held_stream())
    mgr = SubagentManager(
        sessions=sessions, ctx_builder=_mock_ctx_builder_auto_spawn(), stall_idle_secs=120
    )
    mgr._fire_event = AsyncMock()
    mgr._stall_verdict = AsyncMock(return_value=("unknown", ""))  # type: ignore[method-assign]
    info = SubagentInfo(execution_context=execution_for_store(""), id="held-1", task="t", agent="")
    mgr._log_spawned(info)
    gate.note_throttle()
    run = asyncio.create_task(mgr._run(info))
    await async_wait_until(
        lambda: info._request_limit_waiting or run.done(),
        describe=lambda: "the gate holds the prompt",
    )
    assert info._request_limit_waiting, f"the run ended first: {info.status} {info.error}"
    info._pid = 4242
    info._last_activity_mono = time.monotonic() - 900
    later = time.time() + 600
    with patch("kiro_crew.subagent.record_slow_command"):
        for sweep in (later, later + 60):
            await mgr._maybe_flag_stall(info.id, info, sweep)
    assert info.stalled is False, "a prompt the gate holds is not a stall"
    before = info.last_activity
    gate.test_clock.t = gate.cool_until + 1.0
    gate.poke()
    await await_until(run, what="the run ends")
    assert info._request_limit_waiting is False
    assert info.last_activity >= before, "the admission restarts the activity clock"


class _Slot:
    def __init__(self) -> None:
        self.key = "chat-test"
        self.messages: list[dict] = []
        # No retry ladder is open.
        self._transient_5xx_retries = 0
        self._transient_ladder_started = 0.0
        self._transient_ladder_paced = False

    def append(self, role, content, css="", meta=None):
        row = {"role": role, "content": content, "meta": meta or {}}
        self.messages.append(row)
        return row


def test_a_held_chat_turn_shows_the_throttle_row_once():
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_utils import (
        TRANSIENT_NOTICE_META_KEY,
        TRANSIENT_NOTICE_THROTTLE_RETRYING,
    )

    slot = _Slot()
    turn: Any = SimpleNamespace(slot=slot, _prompt_depth=0, _directive_user_origin=True)
    chat_runner._show_request_limit_hold(turn, 20.0)
    chat_runner._show_request_limit_hold(turn, 10.0)
    assert len(slot.messages) == 1
    row = slot.messages[0]
    assert row["role"] == "error"
    assert row["meta"][TRANSIENT_NOTICE_META_KEY] == TRANSIENT_NOTICE_THROTTLE_RETRYING
    nested: Any = SimpleNamespace(slot=_Slot(), _prompt_depth=1, _directive_user_origin=True)
    chat_runner._show_request_limit_hold(nested, 20.0)
    assert nested.slot.messages == []


def test_a_typed_turn_binds_interactive_and_undoes_it():
    from kiro_crew.dashboard import chat_runner

    turn: Any = SimpleNamespace(
        state=SimpleNamespace(), slot=_Slot(), _prompt_depth=0, _directive_user_origin=True
    )
    assert rlg.current_priority() == rlg.PRIORITY_NORMAL
    tokens = chat_runner._bind_request_limit(turn)
    assert rlg.current_priority() == rlg.PRIORITY_INTERACTIVE
    chat_runner._unbind_request_limit(tokens)
    assert rlg.current_priority() == rlg.PRIORITY_NORMAL
    delivered: Any = SimpleNamespace(
        state=SimpleNamespace(), slot=_Slot(), _prompt_depth=0, _directive_user_origin=False
    )
    tokens = chat_runner._bind_request_limit(delivered)
    assert rlg.current_priority() == rlg.PRIORITY_NORMAL
    chat_runner._unbind_request_limit(tokens)


def _held_turn(monkeypatch, *, stopped: bool):
    """A chat turn whose prompt the gate held long enough to show its row."""
    from kiro_crew.dashboard import chat_runner

    monkeypatch.setattr(chat_runner, "_stop_pressed", lambda turn: stopped)
    monkeypatch.setattr(chat_runner, "_should_suppress_requeue", lambda slot: False)
    turn: Any = SimpleNamespace(
        state=SimpleNamespace(),
        slot=_Slot(),
        _prompt_depth=0,
        _directive_user_origin=True,
        _turn_emitted=False,
    )
    binding = chat_runner._bind_request_limit(turn)
    listener = rlg._current_listener()
    assert listener is not None
    listener(20.0)
    return chat_runner, turn, binding


def _notices(slot) -> list[str]:
    from kiro_crew.dashboard.chat_utils import TRANSIENT_NOTICE_META_KEY

    return [row["meta"].get(TRANSIENT_NOTICE_META_KEY) for row in slot.messages]


def test_a_stop_during_the_hold_settles_the_throttle_row(monkeypatch):
    from kiro_crew.dashboard.chat_utils import (
        TRANSIENT_NOTICE_THROTTLE_GIVE_UP,
        TRANSIENT_NOTICE_THROTTLE_RETRYING,
    )

    chat_runner, turn, binding = _held_turn(monkeypatch, stopped=True)
    chat_runner._unbind_request_limit(binding)
    assert _notices(turn.slot) == [
        TRANSIENT_NOTICE_THROTTLE_RETRYING,
        TRANSIENT_NOTICE_THROTTLE_GIVE_UP,
    ]
    assert rlg.current_priority() == rlg.PRIORITY_NORMAL


def test_a_hold_row_stays_for_an_unstopped_or_settled_turn(monkeypatch):
    from kiro_crew.dashboard.chat_utils import TRANSIENT_NOTICE_THROTTLE_RETRYING

    chat_runner, turn, binding = _held_turn(monkeypatch, stopped=False)
    chat_runner._unbind_request_limit(binding)
    assert _notices(turn.slot) == [TRANSIENT_NOTICE_THROTTLE_RETRYING]

    chat_runner, turn, binding = _held_turn(monkeypatch, stopped=True)
    turn.slot.append("assistant", "partial answer")
    chat_runner._unbind_request_limit(binding)
    assert [row["role"] for row in turn.slot.messages] == ["error", "assistant"]


@pytest.mark.asyncio
async def test_a_stop_before_the_hold_row_settles_the_ladder_s_row(gate, monkeypatch):
    """A re-send that a Stop ends before 3 s at the gate still settles the ladder's row."""
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_utils import (
        TRANSIENT_NOTICE_META_KEY,
        TRANSIENT_NOTICE_THROTTLE_GIVE_UP,
        TRANSIENT_NOTICE_THROTTLE_RETRYING,
        TRANSIENT_RETRY_KIND,
        TRANSIENT_THROTTLE_RETRYING_TEXT,
    )

    monkeypatch.setattr(chat_runner, "_stop_pressed", lambda turn: True)
    monkeypatch.setattr(chat_runner, "_should_suppress_requeue", lambda slot: False)
    slot = _Slot()
    # The retry ladder's own pending row for the throttle that it backed off from.
    slot.append(
        "error",
        TRANSIENT_THROTTLE_RETRYING_TEXT,
        meta={
            "kind": TRANSIENT_RETRY_KIND,
            TRANSIENT_NOTICE_META_KEY: TRANSIENT_NOTICE_THROTTLE_RETRYING,
        },
    )
    turn: Any = SimpleNamespace(
        state=SimpleNamespace(),
        slot=slot,
        _prompt_depth=0,
        _directive_user_origin=False,
        _turn_emitted=False,
        _first_event_wait=None,
    )
    gate.note_throttle()
    owner = object()

    async def resend() -> Any:
        binding = chat_runner._bind_request_limit(turn)
        try:
            return await rlg.admit(owner, "kas")
        finally:
            chat_runner._unbind_request_limit(binding)

    task = asyncio.create_task(resend())
    await async_wait_until(
        lambda: gate.is_waiting(owner), describe=lambda: "the re-send waits at the gate"
    )
    # The test clock does not move, so the hold never reaches its own 3 s row.
    assert rlg.abort_waiting(owner)
    ticket = await await_until(task, what="the Stop ends the wait")
    assert ticket.aborted
    assert _notices(slot) == [
        TRANSIENT_NOTICE_THROTTLE_RETRYING,
        TRANSIENT_NOTICE_THROTTLE_GIVE_UP,
    ]


@pytest.mark.asyncio
async def test_a_gate_hold_holds_back_the_first_event_notice(gate):
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_turn.turn_stats import _FirstVisibleClock

    clock = gate.test_clock
    turn: Any = SimpleNamespace(
        state=SimpleNamespace(),
        slot=_Slot(),
        _prompt_depth=0,
        _directive_user_origin=False,
        _turn_emitted=False,
        _first_event_wait=None,
        _first_event=_FirstVisibleClock(clock.t, clock=clock),
    )
    chat_runner._arm_first_event_notice(turn)
    armed = turn._first_event_wait
    gate.note_throttle()

    async def run() -> Any:
        binding = chat_runner._bind_request_limit(turn)
        try:
            ticket = await rlg.admit(object(), "kas")
            ticket.release()
        finally:
            chat_runner._unbind_request_limit(binding)
        return ticket

    task = asyncio.create_task(run())
    await async_wait_until(
        lambda: turn._first_event_wait is None, describe=lambda: "the hold disarms the notice"
    )
    assert armed.cancelled(), "a prompt the gate holds is not sent yet"
    assert turn.slot._retry_wait_until == math.inf, "a scheduled wait, not a stalled chat"
    clock.t = gate.cool_until + 1.0
    gate.poke()
    await await_until(task, what="the gate admits the prompt")
    try:
        rearmed = turn._first_event_wait
        assert rearmed is not None and not rearmed.cancelled(), "the send arms it again"
        assert math.isfinite(turn.slot._retry_wait_until), "the stall window starts at the send"
        clock.t += 2.0
        turn._first_event.mark("event")
        assert turn._first_event.ms == 2000, "first_event_ms starts at the send"
    finally:
        chat_runner._disarm_first_event_notice(turn)


@pytest.mark.asyncio
async def test_a_task_that_a_bound_turn_starts_waits_as_a_normal_prompt(gate):
    """A tool-risk check that a typed turn starts gets no priority, row or watch of it."""
    from kiro_crew.dashboard import chat_runner

    turn: Any = SimpleNamespace(
        state=SimpleNamespace(),
        slot=_Slot(),
        _prompt_depth=0,
        _directive_user_origin=True,
        _turn_emitted=False,
    )
    gate.note_throttle()
    binding = chat_runner._bind_request_limit(turn)
    try:
        assert rlg.current_priority() == rlg.PRIORITY_INTERACTIVE

        async def started_by_the_turn() -> Any:
            ticket = await rlg.admit(object(), "kas")
            ticket.release()
            return rlg.current_priority(), rlg._current_listener(), rlg._current_watch()

        task = asyncio.create_task(started_by_the_turn())
        await async_wait_until(
            lambda: gate._waiters, describe=lambda: "the task waits in the cool-down"
        )
        assert [w.priority for w in gate._waiters] == [rlg.PRIORITY_NORMAL]
        gate.test_clock.t = gate.cool_until + 1.0
        gate.poke()
        await await_until(task, what="the gate admits the task's prompt")
        assert task.result() == (rlg.PRIORITY_NORMAL, None, None)
        assert turn.slot.messages == []
        assert rlg.current_priority() == rlg.PRIORITY_INTERACTIVE, "the turn keeps its binding"
        assert rlg._current_listener() is not None and rlg._current_watch() is not None
    finally:
        chat_runner._unbind_request_limit(binding)
    assert rlg.current_priority() == rlg.PRIORITY_NORMAL


def test_status_lines_name_the_state():
    from kiro_crew.resource_status import request_limit_summary_lines

    assert request_limit_summary_lines(None) == []
    lines = request_limit_summary_lines(
        {
            "enabled": True,
            "state": "cooling",
            "in_flight": 6,
            "limit": 3,
            "cool_remaining_secs": 41.2,
            "waiting": {"interactive": 1, "normal": 4, "background": 2},
            "throttles_total": 9,
            "last_throttle_age_secs": 12,
        }
    )
    assert lines[0].startswith("Kiro request limit")
    assert "Cooling for 41 s" in lines[1] and "a soft cap of 3" in lines[1]
    assert "In flight: 6   waiting: 7" in lines[2]
    assert "Throttles: 9 since start; the last 12 s ago" in lines[3]
    # Typed turns go over the cap by design, so the line does not call it a maximum.
    capped = request_limit_summary_lines(
        {"enabled": True, "state": "capped", "in_flight": 3, "limit": 2}
    )
    assert "Soft cap of 2 prompts in flight" in capped[1] and "Typed turns" in capped[1]
    assert "In flight: 3" in capped[2]
    off = request_limit_summary_lines({"enabled": False})
    assert "Off" in off[1] and len(off) == 2
    # The gate counts throttles while it is off, so the line that says so stays.
    counted = request_limit_summary_lines(
        {"enabled": False, "throttles_total": 4, "last_throttle_age_secs": 7}
    )
    assert counted[2:] == ["  Throttles: 4 since start; the last 7 s ago"]
    # A total without an age still shows.
    ageless = request_limit_summary_lines({"enabled": False, "throttles_total": 4})
    assert ageless[2:] == ["  Throttles: 4 since start"]


@pytest.mark.parametrize("answers", [True, False])
def test_a_tool_server_reads_the_gateway_status_once(monkeypatch, answers):
    """Both remote blocks come from one GET, so a hung gateway costs one timeout."""
    from kiro_crew import mcp_core
    from kiro_crew import resource_status as host_status
    from kiro_crew.mcp_tools import spawn

    payload = {
        "adaptive": {"enabled": True, "mode": "aimd", "effective_exec_cap": 2, "exec_ceiling": 8},
        "request_limit": {"enabled": True, "state": "capped", "in_flight": 1, "limit": 3},
    }
    calls: list[str] = []

    def get(path, **_kw):
        calls.append(path)
        if not answers:
            raise TimeoutError("timed out")
        return payload

    rstatus = SimpleNamespace(
        posture="ample",
        under_pressure=False,
        memory_pressure_held=False,
        memory_pressure_level=None,
        summary_lines=lambda: ["Memory: 19G free"],
    )
    floor = host_status.SpawnFloorReading(floor_gb=2.0, available_gb=16.0, min_start_gb=2.15)
    monkeypatch.setattr(host_status, "probe", lambda: rstatus)
    monkeypatch.setattr(host_status, "adaptive_state", lambda: None)
    monkeypatch.setattr(host_status, "spawn_floor_reading", lambda remote: floor)
    monkeypatch.setattr(host_status, "temp_headroom_lines", lambda: [])
    monkeypatch.setattr(spawn, "session_memory_lines", lambda: [])
    monkeypatch.setattr(spawn, "_caller_runs_remotely", lambda: False)
    monkeypatch.setattr(spawn, "KiroCrewConfig", SimpleNamespace(load=lambda: object()))
    monkeypatch.setattr(spawn, "resolve_max_subagents", lambda _cfg: 0)
    monkeypatch.setattr(mcp_core, "_get", get)
    out = spawn.resource_status("resource_status", {})
    assert calls == ["/api/spawn/adaptive"]
    assert ("Execution cap: 2/8" in out) is answers
    assert ("Soft cap of 3 prompts in flight" in out) is answers


class _UserRate(Exception):
    user_rate_limit = True
    user_rate_limit_gated = True


def test_the_ladder_delay_waits_out_the_cool_down_at_any_attempt(gate):
    from kiro_crew.dashboard import chat_runner

    gate.note_throttle()
    left = gate.cool_remaining()
    assert chat_runner._throttle_retry_base_delay(_UserRate(), 5000) == pytest.approx(left)


def test_with_no_gate_the_ladder_delay_is_its_capped_curve():
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.llm_helpers_parts.backend_errors import THROTTLE_RETRY_BASE_DELAY

    rlg.uninstall()
    third = THROTTLE_RETRY_BASE_DELAY * 4
    for attempt in (3, 5000):
        delay = chat_runner._throttle_retry_base_delay(_UserRate(), attempt)
        assert third <= delay <= third * 1.25
    assert chat_runner._throttle_retry_base_delay(Exception(), 1) < THROTTLE_RETRY_BASE_DELAY * 1.25


@pytest.mark.asyncio
async def test_a_held_turn_that_kiro_throttles_shows_one_pending_row(gate, tmp_path, monkeypatch):
    from unittest.mock import AsyncMock, patch

    from chat_test_helpers import drain_background_tasks
    from test_chat_requeue_resolved_stop import _client, _state, _wire

    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.dashboard.chat_utils import (
        TRANSIENT_NOTICE_META_KEY,
        TRANSIENT_NOTICE_THROTTLE_RETRYING,
    )
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    sent: list[str] = []

    async def _stream(msg):
        sent.append(msg)
        if len(sent) == 1:
            # The gate held the first send long enough to show its row, then Kiro
            # throttled it before any token.
            listener = rlg._current_listener()
            assert listener is not None
            listener(20.0)
            raise _raised(_LIVE_FRAME)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="answered")
        yield LLMEvent(kind=EVENT_COMPLETE)

    state = _state(tmp_path, monkeypatch)
    monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ())
    _wire(state, _client(_stream))
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    with patch.object(chat_runner, "_recovery_delay", new_callable=AsyncMock):
        await _run_chat(state, slot, "hello")
        await drain_background_tasks(state)
    assert sent == ["hello", "hello"]
    pending = [
        row
        for row in slot.messages
        if (row.get("meta") or {}).get(TRANSIENT_NOTICE_META_KEY)
        == TRANSIENT_NOTICE_THROTTLE_RETRYING
    ]
    assert len(pending) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("paced", [True, False], ids=["gate-on", "gate-off"])
async def test_a_turn_that_kiro_throttles_after_output_again_and_again_ends_answered(
    gate, tmp_path, monkeypatch, paced
):
    """A long turn makes many model calls, and Kiro can refuse one after each part of it.
    With the gate on, every such throttle continues the turn. With it off, the turn gets
    its one continue and then ends on the throttle card."""
    from unittest.mock import AsyncMock, patch

    from chat_test_helpers import drain_background_tasks
    from test_chat_requeue_resolved_stop import _client, _state, _wire

    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    if not paced:
        monkeypatch.setattr(rlg, "gate_enabled", lambda: False)
    sent: list[str] = []

    async def _stream(msg):
        sent.append(msg)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=f"part {len(sent)}")
        if len(sent) <= 3:
            raise _raised(_LIVE_FRAME)
        yield LLMEvent(kind=EVENT_COMPLETE)

    state = _state(tmp_path, monkeypatch)
    monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ())
    _wire(state, _client(_stream))
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    with patch.object(chat_runner, "_recovery_delay", new_callable=AsyncMock):
        await _run_chat(state, slot, "hello")
        await drain_background_tasks(state)
    answered = 4 if paced else 2
    assert sent[0] == "hello" and len(sent) == answered
    assert all("Continue from where it stopped" in msg for msg in sent[1:])
    parts = [row["content"] for row in slot.messages if row.get("role") == "assistant"]
    assert parts == [f"part {n}" for n in range(1, answered + 1)]
    assert _ends_on_the_throttle_card(slot) is not paced


@pytest.mark.asyncio
async def test_a_5xx_after_a_paced_continue_still_ends_the_turn(gate, tmp_path, monkeypatch):
    """Only the limit the gate paces continues again: a server error keeps the one continue."""
    from unittest.mock import AsyncMock, patch

    from chat_test_helpers import drain_background_tasks
    from test_chat_requeue_resolved_stop import _client, _state, _wire
    from test_dashboard_chat import TestRunChatTransientRetry

    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent

    sent: list[str] = []

    async def _stream(msg):
        sent.append(msg)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=f"part {len(sent)}")
        if len(sent) == 1:
            raise _raised(_LIVE_FRAME)
        raise AcpError(TestRunChatTransientRetry._TRANSIENT)

    state = _state(tmp_path, monkeypatch)
    monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ())
    _wire(state, _client(_stream))
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    with patch.object(chat_runner, "_recovery_delay", new_callable=AsyncMock):
        await _run_chat(state, slot, "hello")
        await drain_background_tasks(state)
    assert len(sent) == 2
    last = [row for row in slot.messages if row.get("role") != "done"][-1]
    assert last["role"] == "error" and last["content"].startswith("Error:")


@pytest.mark.asyncio
@pytest.mark.parametrize("cut_by", ["refusal", "5xx"])
async def test_output_gives_a_later_refusal_the_whole_wait_again(
    gate, tmp_path, monkeypatch, cut_by
):
    """A turn is refused before output, then works longer than the wait, then is cut after
    output. A continue that is refused before its own output waits on a new window, not on
    the one that opened with the first refusal."""
    from unittest.mock import AsyncMock, patch

    from chat_test_helpers import drain_background_tasks
    from test_chat_requeue_resolved_stop import _client, _state, _wire
    from test_dashboard_chat import TestRunChatTransientRetry

    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    sent: list[str] = []

    async def _stream(msg):
        sent.append(msg)
        if len(sent) == 2:
            slot._transient_ladder_started -= rlg.wait_secs() + 1
        if len(sent) in (2, 4):
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=f"part {len(sent)}")
        if len(sent) == 2 and cut_by == "5xx":
            raise AcpError(TestRunChatTransientRetry._TRANSIENT)
        if len(sent) < 4:
            raise _raised(_LIVE_FRAME)
        yield LLMEvent(kind=EVENT_COMPLETE)

    state = _state(tmp_path, monkeypatch)
    monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ())
    _wire(state, _client(_stream))
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    with patch.object(chat_runner, "_recovery_delay", new_callable=AsyncMock):
        await _run_chat(state, slot, "hello")
        await drain_background_tasks(state)
    parts = [row["content"] for row in slot.messages if row.get("role") == "assistant"]
    assert parts == ["part 2", "part 4"]
    assert not _ends_on_the_throttle_card(slot)


async def _throttled_once(
    state,
    slot,
    during_backoff=None,
    *,
    error: Exception | None = None,
    resend=None,
    typed: bool = False,
) -> list[str]:
    """Run one chat turn that Kiro throttles on its first send; return what was sent.

    *error* replaces the per-user throttle of the first send. *resend*, when given,
    runs before the re-send; when it returns False the re-send ends unsent, as
    ``AcpSessionHandle.prompt`` ends an aborted wait at the gate. *typed* makes it a
    message that the person typed in the dashboard.
    """
    from unittest.mock import AsyncMock, patch

    from chat_test_helpers import drain_background_tasks
    from test_chat_requeue_resolved_stop import _client, _wire

    from kiro_crew.acp.types import STOP_REASON_CANCELLED
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    sent: list[str] = []

    async def _stream(msg):
        if sent and resend is not None and not await resend():
            yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_CANCELLED)
            return
        sent.append(msg)
        if len(sent) == 1:
            raise error if error is not None else _raised(_LIVE_FRAME)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="answered")
        yield LLMEvent(kind=EVENT_COMPLETE)

    _wire(state, _client(_stream))
    with patch.object(
        chat_runner, "_recovery_delay", new_callable=AsyncMock, side_effect=during_backoff
    ):
        await _run_chat(state, slot, "hello", _directive_user_origin=typed)
        await drain_background_tasks(state)
    return sent


def _ends_on_the_throttle_card(slot) -> bool:
    from kiro_crew.dashboard.chat_utils import TRANSIENT_RETRY_KIND

    last = [row for row in slot.messages if row.get("role") != "done"][-1]
    meta = last.get("meta") or {}
    return (
        last.get("role") == "error"
        and meta.get("error_kind") == "throttle"
        and meta.get("kind") != TRANSIENT_RETRY_KIND
    )


@pytest.mark.asyncio
async def test_a_wait_shorter_than_the_cool_down_ends_the_turn_unsent(gate, tmp_path, monkeypatch):
    """With the gate on, the wait is the whole budget: the attempt count of main does not apply."""
    from test_chat_requeue_resolved_stop import _state

    from kiro_crew.dashboard import chat_runner

    state = _state(tmp_path, monkeypatch)
    monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ())
    monkeypatch.setattr(rlg, "wait_secs", lambda: 1.0)  # flake-ok: a test clock, no real wait
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    sent = await _throttled_once(state, slot)
    assert gate.cool_remaining() > 1.0
    assert sent == ["hello"]
    assert _ends_on_the_throttle_card(slot)


@pytest.mark.asyncio
async def test_two_turns_that_kiro_throttles_keep_the_conversation(gate, tmp_path, monkeypatch):
    """Kiro's per-user limit is no evidence against the conversation: no canary, no discard."""
    from unittest.mock import AsyncMock, patch

    from test_chat_requeue_resolved_stop import _state

    from kiro_crew.dashboard import chat_runner

    state = _state(tmp_path, monkeypatch)
    monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ())
    monkeypatch.setattr(rlg, "wait_secs", lambda: 1.0)  # flake-ok: a test clock, no real wait
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    with patch.object(
        chat_runner, "run_bg_oneliner", new_callable=AsyncMock, return_value="OK"
    ) as canary:
        for _ in range(2):
            assert await _throttled_once(state, slot) == ["hello"]
            assert _ends_on_the_throttle_card(slot)
    canary.assert_not_awaited()
    state.sessions.discard_conversation.assert_not_awaited()
    assert slot._prestream_exhausted_cycles == 0


def _held_resend(gate, step: float):
    """A re-send that waits at the gate for 600 s, until the clock moves *step* seconds."""
    owner = object()

    async def _move_the_clock() -> None:
        await async_wait_until(
            lambda: gate.is_waiting(owner), describe=lambda: "the re-send waits at the gate"
        )
        gate.test_clock.t += step
        gate.poke()

    async def _resend() -> bool:
        # A prompt of another session is throttled after the ladder queued the re-send.
        gate.cool_until = gate.test_clock.t + 600.0
        stepper = asyncio.create_task(_move_the_clock())
        try:
            ticket = await rlg.admit(owner, "kas")
        finally:
            stepper.cancel()
        ticket.release()
        return not ticket.aborted

    return _resend


@pytest.mark.asyncio
async def test_a_re_send_that_the_gate_holds_past_the_wait_ends_unsent(gate, tmp_path, monkeypatch):
    """The wait bounds the re-send's hold too, and Resume then sends the person's own words.

    The ladder took the failed prompt out of the engine's history before the re-send, so
    a Resume that names "the most recent request" would point at an older one.
    """
    from unittest.mock import AsyncMock, MagicMock, patch

    from test_chat_requeue_resolved_stop import _state
    from test_continue_unsent_message import _press_resume

    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_utils import (
        TRANSIENT_NOTICE_META_KEY,
        TRANSIENT_NOTICE_THROTTLE_GIVE_UP,
        RecoveryPayload,
    )

    state = _state(tmp_path, monkeypatch)
    monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ())
    monkeypatch.setattr(rlg, "wait_secs", lambda: 300.0)  # flake-ok: a test clock, no real wait
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    slot.append("user", "hello", "msg msg-u")
    with patch.object(chat_runner, "_notify_turn_died") as bell:
        sent = await _throttled_once(state, slot, resend=_held_resend(gate, 301.0), typed=True)
    assert sent == ["hello"]
    # As after a Stop in the hold: the ladder's throttle give-up row is last.
    last = [row for row in slot.messages if row.get("role") != "done"][-1]
    assert last["role"] == "error"
    assert (last.get("meta") or {}).get(
        TRANSIENT_NOTICE_META_KEY
    ) == TRANSIENT_NOTICE_THROTTLE_GIVE_UP
    assert slot._transient_5xx_retries == 0, "the next turn starts a fresh ladder"
    assert [call.args[1] for call in bell.call_args_list] == ["chat_stopped_error"]

    with (
        patch("kiro_crew.dashboard.chat_handlers.sel", return_value=MagicMock()),
        patch(
            "kiro_crew.dashboard.chat_handlers._start_next_queued_turn",
            AsyncMock(return_value=True),
        ),
    ):
        assert await _press_resume(slot) == 200
    assert slot._queue[0]["content"] == "hello"
    assert slot._queue[0]["payload"] == RecoveryPayload.ORIGINAL


@pytest.mark.asyncio
async def test_a_message_that_nobody_typed_waits_past_the_wait_and_is_sent(
    gate, tmp_path, monkeypatch
):
    """Resume could not send it again, and the engine does not hold it, so it never ends unsent."""
    from test_chat_requeue_resolved_stop import _state

    from kiro_crew.dashboard import chat_runner

    state = _state(tmp_path, monkeypatch)
    monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ())
    monkeypatch.setattr(rlg, "wait_secs", lambda: 300.0)  # flake-ok: a test clock, no real wait
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    slot.append("user", "hello", "msg msg-u")
    # The clock passes the wait and the cool-down in one step: a wait limit would win.
    sent = await _throttled_once(state, slot, resend=_held_resend(gate, 601.0))
    assert sent == ["hello", "hello"]
    assert [row["content"] for row in slot.messages if row.get("role") == "assistant"] == [
        "answered"
    ]
    assert slot._unsent_resends is None


@pytest.mark.asyncio
async def test_a_throttle_in_the_backoff_that_outlasts_the_wait_ends_before_the_rewind(
    gate, tmp_path, monkeypatch
):
    """The turn ends with the failed prompt still in the engine's history, as on main."""
    from unittest.mock import AsyncMock, patch

    from test_chat_requeue_resolved_stop import _state

    from kiro_crew.dashboard import chat_runner

    state = _state(tmp_path, monkeypatch)
    monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ())
    monkeypatch.setattr(rlg, "wait_secs", lambda: 300.0)  # flake-ok: a test clock, no real wait
    slot = state.get_or_create_slot("s1")
    slot._titled = True

    def _another_throttle(_delay):
        # A prompt of another session is throttled while this turn backs off.
        gate.cool_until = gate.test_clock.t + 600.0

    with patch.object(chat_runner, "_discard_unanswered_attempt", new_callable=AsyncMock) as rewind:
        sent = await _throttled_once(state, slot, during_backoff=_another_throttle)
    rewind.assert_not_awaited()
    assert sent == ["hello"]
    assert _ends_on_the_throttle_card(slot)
    assert slot._transient_5xx_retries == 0, "the next turn starts a fresh ladder"


@pytest.mark.asyncio
async def test_a_re_send_goes_in_the_last_second_of_the_wait_once_the_cool_down_is_over(
    gate, tmp_path, monkeypatch
):
    from test_chat_requeue_resolved_stop import _state

    from kiro_crew.dashboard import chat_runner

    state = _state(tmp_path, monkeypatch)
    monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ())
    slot = state.get_or_create_slot("s1")
    slot._titled = True

    def _the_cool_down_ends(_delay):
        gate.test_clock.t = gate.cool_until
        monkeypatch.setattr(rlg, "recovery_left", lambda *_a, **_k: 0.5)

    sent = await _throttled_once(state, slot, during_backoff=_the_cool_down_ends)
    assert sent == ["hello", "hello"]
    assert not _ends_on_the_throttle_card(slot)


@pytest.mark.asyncio
async def test_only_a_paced_ladder_s_typed_re_send_has_a_wait_expiry(gate, tmp_path, monkeypatch):
    """A 5xx ladder's re-send waits at the gate as before: the per-user wait is not its budget.

    A message that nobody typed has none either: Resume could not send it again.
    """
    from test_chat_requeue_resolved_stop import _state

    from kiro_crew.dashboard import chat_runner

    state = _state(tmp_path, monkeypatch)
    monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ())
    seen: list[object] = []

    async def _resend() -> bool:
        seen.append(rlg._current_expiry())
        return True

    hiccup = AcpError("InternalServerError: backend hiccup", transient=True)
    for key, error, typed in (
        ("s5xx", hiccup, True),
        ("sdelivered", None, False),
        ("styped", None, True),
    ):
        slot = state.get_or_create_slot(key)
        slot._titled = True
        slot.append("user", "hello", "msg msg-u")
        sent = await _throttled_once(state, slot, error=error, resend=_resend, typed=typed)
        assert sent == ["hello", "hello"]
    assert [expiry is not None for expiry in seen] == [False, False, True]


@pytest.mark.asyncio
async def test_a_gate_turned_off_during_the_backoff_sends_the_re_send_of_main(
    gate, tmp_path, monkeypatch
):
    from test_chat_requeue_resolved_stop import _state

    from kiro_crew.dashboard import chat_runner

    state = _state(tmp_path, monkeypatch)
    monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ())
    slot = state.get_or_create_slot("s1")
    slot._titled = True

    def _operator_turns_the_gate_off(_delay):
        monkeypatch.setattr(rlg, "gate_enabled", lambda: False)

    sent = await _throttled_once(state, slot, during_backoff=_operator_turns_the_gate_off)
    assert sent == ["hello", "hello"]
    assert not _ends_on_the_throttle_card(slot)


@pytest.mark.asyncio
async def test_with_the_gate_off_a_short_wait_keeps_the_attempts_of_main(
    gate, tmp_path, monkeypatch
):
    from test_chat_requeue_resolved_stop import _state

    from kiro_crew.dashboard import chat_runner

    state = _state(tmp_path, monkeypatch)
    monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ())
    monkeypatch.setattr(rlg, "gate_enabled", lambda: False)
    monkeypatch.setattr(rlg, "wait_secs", lambda: 1.0)  # flake-ok: a test clock, no real wait
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    assert await _throttled_once(state, slot) == ["hello", "hello"]


def test_with_the_gate_off_the_first_re_send_adds_its_row_as_main_does(gate, monkeypatch):
    from kiro_crew.dashboard import chat_runner

    assert chat_runner._keeps_pending_row(_UserRate(), False)
    assert not chat_runner._keeps_pending_row(Exception(), False)
    monkeypatch.setattr(rlg, "gate_enabled", lambda: False)
    assert not chat_runner._keeps_pending_row(_UserRate(), False)
    assert chat_runner._keeps_pending_row(_UserRate(), True)
