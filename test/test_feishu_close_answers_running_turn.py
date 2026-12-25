"""A Feishu turn running when the client closes still answers the person.

Feishu replies once, at the end of a turn, so a person whose turn a restart cuts sees
nothing at all unless the turn's own teardown can still send its reply (what it had
streamed, or the error line). Discord, Webex, WeCom and Teams cancel and await their
in-flight turns before closing the session those turns send through; ``LarkClient.close``
must do the same before it shuts the executor its replies go through.

The fake SDK is the one ``test_feishu_client`` installs: it records each reply request
the way the real SDK would send it. The turn is the real dispatcher and renderer.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_feishu_client import _fake_lark_sdk  # noqa: F401 -- autouse SDK stub
from test_feishu_dispatch import FakeCtx, FakeProvider, FakeSessions, _dispatcher, _inbound

from kiro_crew.acp.types import EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.testing.wait import (
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    await_until,
    finished,
)


class _CutProvider(FakeProvider):
    """Streams one chunk, then holds the turn open until ``close()`` cancels it.

    Setting ``session_closed`` first ends the turn on its own, with an agent error.
    """

    def __init__(self) -> None:
        super().__init__([])
        self.streaming = asyncio.Event()
        self.session_closed = asyncio.Event()

    async def stream(self, message: str):  # type: ignore[override]
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="partial answer")
        self.streaming.set()
        await self.session_closed.wait()
        raise RuntimeError("agent process died")


class _SilentCutProvider(_CutProvider):
    """Holds the turn open before any text, until ``close()`` cancels it."""

    async def stream(self, message: str):  # type: ignore[override]
        self.streaming.set()
        await self.session_closed.wait()
        raise RuntimeError("agent process died")
        yield  # an async generator, like the real stream


@pytest.fixture
def long_grace(monkeypatch: pytest.MonkeyPatch) -> None:
    """A grace as long as the test's own lost-run bound, so the drain never cuts a reply."""
    from kiro_crew.feishu import client as client_mod

    monkeypatch.setattr(client_mod, "_CLOSE_DRAIN_GRACE_S", FALLBACK_TIMEOUT_SECS, raising=False)


def _replies(client: Any) -> list[str]:
    return [str(getattr(req, "_body", req)._content) for req in client._lark.im.v1.message.calls]


async def _running_turn(provider: _CutProvider, sessions: FakeSessions) -> Any:
    from kiro_crew.feishu.client import LarkClient

    dispatcher = _dispatcher(sessions, FakeCtx(), None)
    client = LarkClient(app_id="a", app_secret="s", on_message=dispatcher.handle_message)
    dispatcher.client = client
    await client.start()
    client._deliver(_inbound("hello"))
    await await_until(provider.streaming, what="the turn streaming")
    return client


@pytest.mark.asyncio
async def test_a_turn_cut_by_close_still_answers_the_person(long_grace: None) -> None:
    provider = _CutProvider()
    sessions = FakeSessions(provider)
    client = await _running_turn(provider, sessions)

    await finished(client.close(), "close()")
    await async_wait_until(
        lambda: bool(sessions.released), describe=lambda: "the cut turn never released"
    )

    replies = _replies(client)
    assert len(replies) == 1, f"the person got {len(replies)} reply(ies) for a cut turn"
    assert "partial" in replies[0], "what the turn had streamed is delivered, not dropped"


@pytest.mark.asyncio
async def test_a_turn_cut_by_close_before_any_text_sends_the_error_line(
    long_grace: None,
) -> None:
    provider = _SilentCutProvider()
    sessions = FakeSessions(provider)
    client = await _running_turn(provider, sessions)

    await finished(client.close(), "close()")
    await async_wait_until(
        lambda: bool(sessions.released), describe=lambda: "the cut turn never released"
    )

    replies = _replies(client)
    assert len(replies) == 1, f"the person got {len(replies)} reply(ies) for a cut turn"
    assert "出错了" in replies[0], "the renderer's own error line is delivered"


@pytest.mark.asyncio
async def test_a_turn_that_finished_before_close_is_answered_once() -> None:
    """The guarded behaviour stays: a turn that ends on its own sends its answer."""
    provider = _CutProvider()
    provider.session_closed.set()
    sessions = FakeSessions(provider)
    client = await _running_turn(provider, sessions)
    await async_wait_until(
        lambda: bool(sessions.released), describe=lambda: "the turn never released"
    )

    await finished(client.close(), "close()")

    assert len(_replies(client)) == 1


@pytest.mark.asyncio
async def test_a_turn_cancelled_while_it_sends_its_reply_still_sends_it(
    long_grace: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cancel waits for a reply already being sent, rather than dropping it."""
    from kiro_crew.feishu.client import LarkClient

    sending = asyncio.Event()
    go = asyncio.Event()
    send_reply = LarkClient.send_reply

    async def _held_send(self: Any, message_id: str, text: str) -> bool:
        sending.set()
        await go.wait()
        return await send_reply(self, message_id, text)

    monkeypatch.setattr(LarkClient, "send_reply", _held_send)
    provider = _CutProvider()
    provider.session_closed.set()
    sessions = FakeSessions(provider)
    client = await _running_turn(provider, sessions)
    await await_until(sending, what="the reply send")
    (turn,) = client._handler_tasks

    closing = asyncio.ensure_future(client.close())
    await async_wait_until(
        lambda: turn.cancelling() > 0, describe=lambda: "close() never cancelled the turn"
    )
    go.set()
    await await_until(closing, what="close()")

    replies = _replies(client)
    assert len(replies) == 1, f"the person got {len(replies)} reply(ies) for a cut turn"
    assert "partial" in replies[0]


@pytest.mark.asyncio
async def test_close_finishes_when_a_turn_does_not_stop_on_its_cancel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The drain is bounded: a turn that swallows its cancel cannot hold up close()."""
    from kiro_crew.feishu import client as client_mod
    from kiro_crew.feishu.client import LarkClient

    monkeypatch.setattr(client_mod, "_CLOSE_DRAIN_GRACE_S", 0, raising=False)
    started = asyncio.Event()
    release = asyncio.Event()

    async def _stubborn(_inbound: Any) -> None:
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            await release.wait()

    client = LarkClient(app_id="a", app_secret="s", on_message=_stubborn)
    await client.start()
    client._deliver(_inbound("hello"))
    await await_until(started, what="the turn start")
    (turn,) = client._handler_tasks

    await finished(client.close(), "close()")

    assert not turn.done(), "the turn is meant to outlive close() here"
    release.set()
    await await_until(turn, what="the released turn")
    assert not client._handler_tasks
