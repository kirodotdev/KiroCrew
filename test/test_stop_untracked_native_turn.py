"""Stop must end a turn the session's handle does not track while the engine runs it.

Covers B063. ``stop_turn`` asks the provider to cancel. When the handle's
``is_turn_active`` reads False but the engine still runs the prompt, a ``"no_turn"``
answer makes ``stop_turn`` report ``"idle"``: every Stop is a no-op and only
``session_close`` ends the turn.

The signal that tells the two apart is the engine's own: a prompt's routed request
id stays in the runtime's table until the engine answers it (the reader pops it
before it queues the answer). These tests run the REAL ``AcpSessionHandle.prompt``
generator, the REAL ``AcpRuntime.send_request`` and ``mark_turn_active``, the REAL
provider chain and the REAL ``stop_turn``; only the process write is a stub, and
an engine answer is written the way the reader writes it (pop the routed id, then
queue the frame).
"""

from __future__ import annotations

import asyncio
import logging
import time
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import session_lifecycle
from kiro_crew.acp import runtime_session_registry, runtime_wire
from kiro_crew.acp.client_turn import _TOOL_INTERRUPTED_MARKER
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import (
    METHOD_SESSION_UPDATE,
    STOP_REASON_CANCEL_UNACKED,
    STOP_REASON_END_TURN,
    JsonRpcMessage,
)
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.providers.base import EVENT_COMPLETE
from kiro_crew.session_lifecycle import SessionLifecycleService, SessionLifecycleState
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, await_until

_KEY = "dashboard:chat-b063"
_SID = "sA"


class _Engine:
    """The runtime half these tests need: real wire and registry code over a stub write."""

    def __init__(self, *, cloud: bool = False) -> None:
        self.queue: asyncio.Queue = asyncio.Queue()
        self.prompt_sent = asyncio.Event()
        self.answers_prompt = False
        # Set to an unset event to hold every write at the stdin lock, before the
        # frame goes out; ``write_waiting`` reports that a write reached it.
        self.lock_gate: asyncio.Event | None = None
        self.write_waiting = asyncio.Event()
        rt = MagicMock()
        rt.is_alive.return_value = True
        rt.acp_backend = ""
        rt.is_cloud_sandbox = cloud
        rt._dead = False
        rt._process = MagicMock(returncode=None)
        rt._native_skill_projection = None
        rt._launch_agent = ""
        rt._agent = ""
        rt._next_id = 7
        rt._last_activity = 0.0
        rt._session_queues = {_SID: self.queue}
        rt._routed_requests = {}
        rt._prompt_request_ids = set()
        rt._turn_active_sessions = set()
        rt._write_request_bounded = AsyncMock(side_effect=self._write)
        rt.send_notification = AsyncMock()
        rt.send_request = types.MethodType(runtime_wire.send_request, rt)
        rt.mark_turn_active = types.MethodType(runtime_session_registry.mark_turn_active, rt)
        # Bound only where they exist, so this module still collects on main.
        for name in ("session_prompt_unanswered", "forget_routed_request"):
            fn = getattr(runtime_session_registry, name, None)
            setattr(rt, name, types.MethodType(fn, rt) if fn is not None else None)
        self.rt = rt

    async def _write(self, data, req_id, method, *, before_write=None, **_kw) -> None:
        # The real writer's order: wait for the stdin lock, run ``before_write``
        # under it, then write the frame.
        if self.lock_gate is not None:
            self.write_waiting.set()
            await self.lock_gate.wait()
        if before_write is not None:
            before_write()
        self.prompt_sent.set()
        if self.answers_prompt:
            self.answer(req_id)

    def answer(self, req_id: int, stop_reason: str = STOP_REASON_END_TURN) -> None:
        """The engine answers the prompt, delivered as the reader delivers it."""
        self.rt._routed_requests.pop(req_id, None)
        self.queue.put_nowait(JsonRpcMessage(id=req_id, result={"stopReason": stop_reason}))

    def chunk(self, text: str = "still working ") -> None:
        """One streamed text chunk of the running turn."""
        self.queue.put_nowait(
            JsonRpcMessage(
                method=METHOD_SESSION_UPDATE,
                params={
                    "sessionId": _SID,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": text},
                    },
                },
            )
        )


def _chat_provider(handle: AcpSessionHandle, rt: MagicMock) -> AcpProvider:
    """The chat's ``AcpProvider`` over the shared-runtime session provider."""
    with patch("kiro_crew.providers.acp.AcpClient"):
        wrapper = AcpProvider()
    wrapper._client = AcpSessionProvider(handle, rt)  # type: ignore[assignment]
    return wrapper


class _FakeOwner:
    """The slice of the lifecycle owner ``stop_turn`` reaches."""

    def __init__(self, provider: AcpProvider) -> None:
        self._sessions = {
            _KEY: SimpleNamespace(provider=provider, queue=[], prev_turn_cancelled=False)
        }
        self._compacting: set[str] = set()
        self._background_tasks: set = set()
        # A zero Stop budget: the cancel is sent and the poll answers at once, so
        # no test waits on a clock (an answered prompt reads acked on the first read).
        self._cfg = SimpleNamespace(
            agent=SimpleNamespace(soft_stop_budget_secs=0.0)  # flake-ok: zero budget, no wait
        )
        self.reset_calls: list[tuple[str, bool]] = []
        self.abort_calls: list[str] = []

    def _fold_key(self, key: str) -> str:
        return key

    async def _send_abort_for_session(self, key: str, session) -> None:
        self.abort_calls.append(key)

    async def reset(self, key: str, *, stop_shared_children: bool = False) -> None:
        self.reset_calls.append((key, stop_shared_children))


async def _stop(owner: _FakeOwner) -> str:
    deps = SimpleNamespace(
        logger=logging.getLogger("test.b063"),
        monotonic=time.monotonic,
        provider_has_unfinished_turn=lambda provider: False,
    )
    service = SessionLifecycleService(owner, deps, SessionLifecycleState())
    service._respawn_as = AsyncMock()
    outcome = await service.stop_turn(_KEY, force=False, preserve_queue=True)
    if owner._background_tasks:
        # The hard path spawns the respawn; await it (a signal, not a timed barrier).
        await asyncio.gather(*list(owner._background_tasks))
    return outcome


async def _run_to_unacked_end(engine: _Engine) -> AcpSessionHandle:
    """A real turn whose cancel the engine never answers, run until its generator ends."""
    handle = AcpSessionHandle(_SID, engine.queue, engine.rt)
    events: list = []

    async def consume() -> None:
        async for ev in handle.prompt("go", timeout=FALLBACK_TIMEOUT_SECS):
            events.append(ev)

    consumer = asyncio.create_task(consume())
    await await_until(engine.prompt_sent, what="the prompt write")

    async def engine_ignores_the_cancel(method, params) -> None:
        # The engine keeps streaming and never answers: ageing the cancel's stamp
        # by the grace is the grace spent, without a short window or a clock patch.
        handle._cancel_ts -= handle._cancel_grace_secs
        engine.chunk()
        await await_until(handle._turn_done, what="the unacked-cancel terminal")

    engine.rt.send_notification.side_effect = engine_ignores_the_cancel
    first = await _chat_provider(handle, engine.rt).cancel(wait_ack_timeout=FALLBACK_TIMEOUT_SECS)
    await await_until(consumer, what="the prompt generator's end")
    engine.rt.send_notification.side_effect = None

    assert first == "timeout"
    assert events[-1].kind == EVENT_COMPLETE
    assert events[-1].stop_reason == STOP_REASON_CANCEL_UNACKED
    return handle


@pytest.mark.asyncio
async def test_stop_after_an_unacked_cancel_ends_the_backend(monkeypatch):
    """The incident's shape: the first cancel went unanswered, the handle ended the
    turn on its own terminal and its generator cleared the turn mark, yet the engine
    never answered the prompt. The next Stop must end the backend, not report idle."""
    monkeypatch.setattr(session_lifecycle, "allocation_identity", lambda o, k, s: {})
    engine = _Engine()
    handle = await _run_to_unacked_end(engine)

    # What the old signals read: nothing tracks the turn any more.
    assert handle.is_turn_active is False
    assert _SID not in engine.rt._turn_active_sessions
    # What the engine's own state reads: the prompt (id 7) was never answered.
    assert engine.rt._routed_requests.get(7) == _SID

    owner = _FakeOwner(_chat_provider(handle, engine.rt))
    cancels_before = engine.rt.send_notification.await_count
    outcome = await _stop(owner)

    assert outcome == "hard", "a turn the engine still runs must be ended, not reported idle"
    assert owner.reset_calls == [(_KEY, True)]
    assert owner.abort_calls == [_KEY]
    assert engine.rt.send_notification.await_count == cancels_before + 1, "Stop cancels first"


@pytest.mark.asyncio
async def test_stop_after_an_unacked_cancel_is_soft_when_the_engine_answers(monkeypatch):
    """The same untracked turn, but the Stop's session/cancel reaches the engine and
    it answers the prompt: the turn stopped cooperatively, so nothing is reset."""
    monkeypatch.setattr(session_lifecycle, "allocation_identity", lambda o, k, s: {})
    engine = _Engine()
    handle = await _run_to_unacked_end(engine)

    async def engine_answers(method, params) -> None:
        engine.answer(7, "cancelled")

    engine.rt.send_notification.side_effect = engine_answers
    owner = _FakeOwner(_chat_provider(handle, engine.rt))
    outcome = await _stop(owner)

    assert outcome == "soft"
    assert owner.reset_calls == []


@pytest.mark.asyncio
async def test_stop_while_the_runner_finishes_a_completed_turn_stays_idle(monkeypatch):
    """The engine answered the prompt and the consumer still holds the generator open
    (the runner's end-of-turn work), so the turn mark is still set. The engine owes
    nothing, so a Stop then is the honest idle, never a reset of a finished turn."""
    monkeypatch.setattr(session_lifecycle, "allocation_identity", lambda o, k, s: {})
    engine = _Engine()
    engine.answers_prompt = True
    handle = AcpSessionHandle(_SID, engine.queue, engine.rt)
    gen = handle.prompt("go", timeout=FALLBACK_TIMEOUT_SECS)
    try:
        ev = await gen.__anext__()
        while ev.kind != EVENT_COMPLETE:
            ev = await gen.__anext__()
        # Held at the terminal: the generator's finally has not cleared the mark.
        assert _SID in engine.rt._turn_active_sessions
        assert 7 not in engine.rt._routed_requests

        owner = _FakeOwner(_chat_provider(handle, engine.rt))
        outcome = await _stop(owner)
    finally:
        await gen.aclose()

    assert outcome == "idle"
    assert owner.reset_calls == []
    assert engine.rt.send_notification.await_count == 0, "no cancel for a finished turn"


@pytest.mark.asyncio
async def test_a_turn_the_engine_ends_in_band_is_not_owed_an_answer(monkeypatch):
    """kiro-cli's security filter ends a turn with only its tool-interrupted text
    and never answers the prompt: it waits for the next one. The handle ends the
    turn on that marker, so the prompt must stop counting as owed, or every later
    Stop on the idle session would cancel and reset it."""
    monkeypatch.setattr(session_lifecycle, "allocation_identity", lambda o, k, s: {})
    engine = _Engine()
    handle = AcpSessionHandle(_SID, engine.queue, engine.rt)
    consumer = asyncio.create_task(_drain(handle))
    await await_until(engine.prompt_sent, what="the prompt write")
    engine.chunk(_TOOL_INTERRUPTED_MARKER)
    events = await await_until(consumer, what="the marker-ended turn")

    assert events[-1].kind == EVENT_COMPLETE
    assert 7 not in engine.rt._routed_requests

    owner = _FakeOwner(_chat_provider(handle, engine.rt))
    outcome = await _stop(owner)

    assert outcome == "idle"
    assert owner.reset_calls == []
    assert engine.rt.send_notification.await_count == 0


async def _drain(handle: AcpSessionHandle) -> list:
    return [ev async for ev in handle.prompt("go", timeout=FALLBACK_TIMEOUT_SECS)]


@pytest.mark.asyncio
async def test_a_prompt_cancelled_before_its_write_is_not_owed(monkeypatch):
    """A turn deadline cancels the prompt while its write still waits for the
    shared stdin lock, so the engine never gets the frame. Nothing will answer that
    id, so it must not count as owed: a later Stop on the idle session is ``idle``,
    with no cancel and no reset."""
    monkeypatch.setattr(session_lifecycle, "allocation_identity", lambda o, k, s: {})
    engine = _Engine()
    engine.lock_gate = asyncio.Event()
    handle = AcpSessionHandle(_SID, engine.queue, engine.rt)
    consumer = asyncio.create_task(_drain(handle))
    await await_until(engine.write_waiting, what="the prompt write waiting on the lock")
    consumer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await consumer

    assert 7 not in engine.rt._routed_requests
    assert 7 not in engine.rt._prompt_request_ids

    owner = _FakeOwner(_chat_provider(handle, engine.rt))
    outcome = await _stop(owner)

    assert outcome == "idle"
    assert owner.reset_calls == []
    assert engine.rt.send_notification.await_count == 0


@pytest.mark.asyncio
async def test_a_turn_already_cancelled_keeps_its_own_grace():
    """The handle cancelled the turn and its loop still waits for the answer. The
    untracked path must not send a second session/cancel (that would push the
    first one's unacked terminal later), and a pending watchdog probe gives the
    ending to this Stop."""
    engine = _Engine()
    handle = AcpSessionHandle(_SID, engine.queue, engine.rt)
    consumer = asyncio.create_task(_drain(handle))
    await await_until(engine.prompt_sent, what="the prompt write")
    await handle.cancel(_stale_probe=True)
    sent = engine.rt.send_notification.await_count
    try:
        outcome = await _chat_provider(handle, engine.rt).cancel(wait_ack_timeout=0.0)
        assert outcome == "timeout", "sent before, not confirmed within a zero budget"
        assert engine.rt.send_notification.await_count == sent
        assert handle._stale_probe is False
    finally:
        engine.answer(7, "cancelled")
        await await_until(consumer, what="the cancelled turn's end")


@pytest.mark.asyncio
async def test_a_runtime_that_dies_during_the_wait_is_an_error():
    """A runtime that dies while the Stop waits for the engine answered nothing:
    the cancel reports an error, not an acknowledgement."""
    engine = _Engine()
    handle = await _run_to_unacked_end(engine)

    async def runtime_dies(method, params) -> None:
        engine.rt.is_alive.return_value = False

    engine.rt.send_notification.side_effect = runtime_dies
    outcome = await _chat_provider(handle, engine.rt).cancel(wait_ack_timeout=0.0)

    assert outcome == "error"


@pytest.mark.asyncio
async def test_a_cloud_turn_is_not_cancelled_as_untracked(monkeypatch):
    """A Kiro Cloud turn runs off this process (``turn_survives_disconnect``): a local
    reset would not end it, so the untracked path leaves it as main did."""
    monkeypatch.setattr(session_lifecycle, "allocation_identity", lambda o, k, s: {})
    engine = _Engine(cloud=True)
    handle = await _run_to_unacked_end(engine)

    owner = _FakeOwner(_chat_provider(handle, engine.rt))
    outcome = await _stop(owner)

    assert outcome == "idle"
    assert owner.reset_calls == []
