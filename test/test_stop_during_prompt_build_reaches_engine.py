"""A Stop that lands while a shared-runtime turn builds its prompt must reach the engine.

``_run_turn`` marks the turn active (``_turn_done.clear()``) and only then builds the
request: the prompt blocks off the loop, the batch-guard read and the MCP block refresh.
A Stop in that window finds the turn active, so ``AcpSessionHandle.cancel`` records it
and writes ``session/cancel`` at once. The engine holds no prompt for the session yet,
so that cancel ends nothing; the prompt then goes out and the engine runs the whole
turn the person stopped. The handle says the cancel again once the prompt is written.

The engine double behaves like an ACP backend: a ``session/cancel`` ends the prompt it
holds and does nothing when it holds none. Every wait is on a signal, under the suite's
lost-run bound.
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import MagicMock

import pytest

from kiro_crew.acp import mcp_block_refresh
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeDead
from kiro_crew.acp.transport_errors import AcpProcessDied
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    METHOD_CANCEL,
    METHOD_PROMPT,
    METHOD_SESSION_UPDATE,
    JsonRpcMessage,
)
from kiro_crew.testing.wait import await_until, default_timeout, finished

_SID = "sStop"


class _Engine:
    """One ACP session: a prompt stays open until a cancel or ``finish``."""

    def __init__(self, queue: asyncio.Queue) -> None:
        self.pid = None
        self.is_alive = MagicMock(return_value=True)
        self.supports_image_prompt = False
        self.acp_backend = ""
        self._last_activity = time.monotonic()  # flake-ok: idle-clock origin, never asserted
        self._queue = queue
        self._next_id = 0
        self._open: int | None = None
        self.prompt_open = asyncio.Event()
        self.gated: list[bool] = []
        # For each session/cancel received: did the engine hold a prompt then?
        self.cancels: list[bool] = []
        # Die on a cancel that arrives while a prompt is open, as a broken pipe does.
        self.die_on_cancel_while_open = False

    def session_activity_at(self, session_id: str) -> float | None:
        return None

    def mark_turn_active(self, session_id: str, active: bool) -> None:
        pass

    def _chunk(self, text: str) -> JsonRpcMessage:
        return JsonRpcMessage(
            method=METHOD_SESSION_UPDATE,
            params={
                "sessionId": _SID,
                "update": {"sessionUpdate": "agent_message_chunk", "text": text},
            },
        )

    async def send_request(self, method: str, params: dict, **kwargs: object) -> int:
        assert method == METHOD_PROMPT
        gate = kwargs.get("before_write")
        if callable(gate):
            gate()
        self.gated.append(callable(gate))
        self._next_id += 1
        self._open = self._next_id
        self._queue.put_nowait(self._chunk("Working on it. "))
        self.prompt_open.set()
        return self._next_id

    async def send_notification(self, method: str, params: dict) -> None:
        if method != METHOD_CANCEL:
            return
        self.cancels.append(self._open is not None)
        if self._open is not None and self.die_on_cancel_while_open:
            # What _mark_dead does: poison the session queue, then the write fails.
            self.is_alive.return_value = False
            self._queue.put_nowait(None)
            raise AcpRuntimeDead("pipe broken: engine gone")
        if self._open is not None:
            self._queue.put_nowait(
                JsonRpcMessage(id=self._open, result={"stopReason": "cancelled"})
            )
            self._open = None

    def finish(self) -> None:
        """The engine ends the turn on its own: the rest of the answer, then end_turn."""
        if self._open is None:
            return
        self._queue.put_nowait(self._chunk("Here is the full answer."))
        self._queue.put_nowait(JsonRpcMessage(id=self._open, result={"stopReason": "end_turn"}))
        self._open = None


class _Turn:
    """A handle on the engine double, with its prompt build held at its last await."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        queue: asyncio.Queue = asyncio.Queue()
        self.engine = _Engine(queue)
        self.handle = AcpSessionHandle(_SID, queue, self.engine)
        self.building = asyncio.Event()
        self.release_build = asyncio.Event()
        self.first_event = asyncio.Event()
        self.events: list = []
        real_refresh = mcp_block_refresh.refresh

        async def _held_refresh(session, blocks):
            # The last await of the prompt build: the turn is already marked active.
            self.building.set()
            await self.release_build.wait()
            await real_refresh(session, blocks)

        monkeypatch.setattr(mcp_block_refresh, "refresh", _held_refresh)

    def start(self, **prompt_kwargs: object) -> asyncio.Future:
        async def _consume() -> None:
            async for event in self.handle.prompt(
                "rewrite the release notes", timeout=default_timeout(), **prompt_kwargs
            ):
                self.events.append(event)
                self.first_event.set()

        return asyncio.ensure_future(_consume())

    async def stop_during_build(self) -> None:
        await await_until(self.building, what="the prompt build reaching its last await")
        assert self.handle.is_turn_active, "the turn reads active while its prompt is built"
        await self.handle.cancel()
        self.release_build.set()
        await await_until(self.engine.prompt_open, what="the prompt reaching the engine")
        await await_until(self.first_event, what="the turn's first event")

    def stop_reasons(self) -> list:
        return [e.stop_reason for e in self.events if e.kind == EVENT_COMPLETE]

    def reply(self) -> str:
        return "".join(e.text or "" for e in self.events if e.kind == EVENT_TEXT_CHUNK)


@pytest.mark.asyncio
@pytest.mark.parametrize("gated", [False, True], ids=["plain", "prompt_gate"])
async def test_a_stop_during_the_prompt_build_cancels_the_prompt_the_engine_receives(
    monkeypatch, gated
):
    t = _Turn(monkeypatch)
    turn = t.start(prompt_gate=(lambda: None) if gated else None)
    # The person presses Stop now (the channel stop verbs cancel with no ack wait).
    await t.stop_during_build()
    cancels_while_open = sum(1 for held in t.engine.cancels if held)
    if cancels_while_open == 0:
        # The engine never heard the Stop: it runs the turn to its end.
        t.engine.finish()
    await finished(turn, "the stopped turn")

    assert t.engine.gated == [gated]
    assert t.engine.cancels[0] is False, "the Stop's own cancel went out before the prompt"
    assert cancels_while_open == 1, (
        f"the engine got no session/cancel while it held the prompt "
        f"(cancels seen, True = prompt open: {t.engine.cancels}); it ran the stopped turn"
    )
    assert t.stop_reasons() == ["cancelled"], f"reasons {t.stop_reasons()}, reply {t.reply()!r}"
    assert "full answer" not in t.reply(), f"the stopped turn's answer was delivered: {t.reply()!r}"


@pytest.mark.asyncio
async def test_the_dashboard_stop_waiter_reads_the_build_window_stop_as_acked(monkeypatch):
    """What ``AcpSessionProvider.cancel`` reads to answer ``acked``: the turn is done,
    the cancel was answered inside the grace the first cancel started, and the turn
    ended ``cancelled``, so ``stop_turn`` has no reason to hard-reset the session.
    The grace is ``_CANCEL_GRACE_SECS`` either way: ``cancel`` takes the larger of it
    and the dashboard's 10 s budget."""
    t = _Turn(monkeypatch)
    turn = t.start()
    await t.stop_during_build()
    # A ceiling only: the engine double has already acked the re-sent cancel.
    assert await t.handle.wait_turn_done(timeout=default_timeout()) is True
    await finished(turn, "the stopped turn")

    assert t.handle.cancel_went_unacked is False
    assert t.handle._last_stop_reason == "cancelled"
    assert t.engine.cancels == [False, True]


@pytest.mark.asyncio
async def test_a_prompt_nobody_stops_sends_no_cancel(monkeypatch):
    t = _Turn(monkeypatch)
    turn = t.start()
    await await_until(t.building, what="the prompt build reaching its last await")
    t.release_build.set()
    await await_until(t.first_event, what="the turn's first event")
    t.engine.finish()
    await finished(turn, "the turn")

    assert t.engine.cancels == []
    assert t.stop_reasons() == ["end_turn"]
    assert "full answer" in t.reply()


@pytest.mark.asyncio
async def test_a_stop_after_the_prompt_is_written_sends_one_cancel(monkeypatch):
    t = _Turn(monkeypatch)
    turn = t.start()
    await await_until(t.building, what="the prompt build reaching its last await")
    t.release_build.set()
    await await_until(t.first_event, what="the turn's first event")
    await t.handle.cancel()
    await finished(turn, "the stopped turn")

    assert t.engine.cancels == [True], "one cancel, sent while the engine held the prompt"
    assert t.stop_reasons() == ["cancelled"]


@pytest.mark.asyncio
async def test_a_process_that_dies_on_the_resent_cancel_ends_the_turn_as_a_death(monkeypatch):
    """The re-sent cancel's write failing on a dead process is the dispatch loop's to
    report: the turn ends with the process death, not a hang or an unacked Stop."""
    t = _Turn(monkeypatch)
    t.engine.die_on_cancel_while_open = True
    turn = t.start()
    await await_until(t.building, what="the prompt build reaching its last await")
    await t.handle.cancel()
    t.release_build.set()
    with pytest.raises(AcpProcessDied):
        await finished(turn, "the turn whose process died")

    assert t.engine.cancels == [False, True]
    assert "full answer" not in t.reply()
