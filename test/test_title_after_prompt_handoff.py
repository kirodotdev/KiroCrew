"""A first turn claims its session before its title reaches the background runtime.

The send that starts a session's first turn also starts the title attempt. The
attempt runs on the shared background runtime, whose start holds a lock the turn's
admission waits on, so a title that got there first held the turn back for a
process start. These tests run the real chat runner and the real title attempt
together and read the order off one journal: the turn's session claim, the title's
request to the background runtime, and the first step of the turn's stream.

The attempt is started as ``chat_send`` starts it for a dispatched turn
(``on_send=True``), so a greeting is sent at once only when its turn never reaches the
engine, and otherwise named at that turn's chat_done.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest
from turn_harness import Do, TurnContext, TurnScript, run_turn

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, STOP_REASON_END_TURN, AcpEvent
from kiro_crew.dashboard import chat_title
from kiro_crew.testing.wait import await_until

_REPLY = AcpEvent(kind=EVENT_TEXT_CHUNK, text="the reply")
_DONE = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)


class _Send:
    """What the send handler does beside starting the turn, and one journal of the order."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.journal: list[str] = []
        self.titled = asyncio.Event()
        self.prompted: list[list[dict[str, Any]]] = []
        self.slot: Any = None

        async def _generate(_state: Any, messages: Any, *, session_key: str = "") -> str:
            self.journal.append("title asks the background runtime")
            self.prompted.append(list(messages))
            self.titled.set()
            return "Named"

        monkeypatch.setattr(chat_title, "_generate_title_via_kiro", _generate)
        monkeypatch.setattr(chat_title, "_persist_title", AsyncMock())
        monkeypatch.setattr(chat_title, "maybe_suggest_folder", AsyncMock())
        monkeypatch.setattr(chat_title, "_ticket_key_if_enabled", AsyncMock(return_value=""))
        monkeypatch.setattr(chat_title, "_reveal_title", AsyncMock())

    def setup(self, ctx: TurnContext) -> None:
        # The harness hands over an already-titled slot; this one is brand new.
        ctx.slot._titled = False
        self.slot = ctx.slot
        claim = ctx.state.sessions.get_or_create

        async def _claim(*args: Any, **kwargs: Any) -> Any:
            self.journal.append("turn claims its session")
            return await claim(*args, **kwargs)

        ctx.state.sessions.get_or_create = _claim
        # Runs after the harness publishes the turn's task and before the turn's
        # first step: where the send handler starts the title attempt.
        asyncio.get_running_loop().call_soon(self._start_title, ctx)

    def _start_title(self, ctx: TurnContext) -> None:
        # As chat_send starts it once the turn is dispatched.
        task = asyncio.ensure_future(
            chat_title._maybe_auto_title(ctx.state, ctx.slot, on_send=True)
        )
        ctx.slot._title_task = task
        ctx.state._background_tasks.add(task)
        task.add_done_callback(ctx.state._background_tasks.discard)

    async def title_lands_during_the_stream(self, _ctx: TurnContext) -> None:
        # Bounded: a title that never starts raises here by name. The turn records that
        # as its error, so the test then fails on the journal, with this message in the log.
        await await_until(self.titled, what="the title's request to the background runtime")
        self.journal.append("turn's first stream step")

    async def send_time_attempt_settles(self, ctx: TurnContext) -> None:
        # Before the reply exists: what the send-time attempt does, it does now.
        await await_until(ctx.slot._title_task, what="the send-time title attempt")
        self.journal.append("turn's first stream step")


@pytest.mark.asyncio
async def test_the_title_asks_after_the_claim_and_lands_during_the_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    send = _Send(monkeypatch)

    record = await run_turn(
        TurnScript(
            events=[Do(send.title_lands_during_the_stream), _REPLY, _DONE],
            # One word and no greeting: the send-time attempt sends it while the turn runs.
            message="fix-login-timeout-in-the-auth-service",
            setup=send.setup,
        )
    )

    assert send.journal == [
        "turn claims its session",
        "title asks the background runtime",
        "turn's first stream step",
    ]
    assert [row["content"] for row in record.rows("assistant")] == ["the reply"]
    assert record.window[0]["role"] == "user"


@pytest.mark.asyncio
async def test_a_turn_whose_session_cannot_start_is_titled_once_it_has_ended(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No handoff ever comes, and the session is still named from the person's message.

    A greeting too ("hello"): a turn that never reached the engine gets no chat_done
    attempt, so the send-time attempt is the one that names it.
    """
    send = _Send(monkeypatch)

    await run_turn(
        TurnScript(
            events=[_REPLY, _DONE],
            setup=send.setup,
            allocation_error=RuntimeError("the session could not start"),
        )
    )

    assert send.journal == ["turn claims its session", "title asks the background runtime"]
    assert send.slot._titled is True and send.slot.title == "Named"


@pytest.mark.asyncio
async def test_a_greeting_whose_turn_reaches_the_engine_is_named_at_chat_done(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The send-time attempt sends nothing for "hello"; one call follows, with the reply."""
    send = _Send(monkeypatch)

    await run_turn(
        TurnScript(events=[Do(send.send_time_attempt_settles), _REPLY, _DONE], setup=send.setup)
    )

    assert send.journal == [
        "turn claims its session",
        "turn's first stream step",
        "title asks the background runtime",
    ]
    assert len(send.prompted) == 1
    replies = [row.get("content") for row in send.prompted[0] if row.get("role") == "assistant"]
    assert replies == ["the reply"], "the one naming call reads the turn's reply"
    assert send.slot._titled is True and send.slot.title == "Named"
