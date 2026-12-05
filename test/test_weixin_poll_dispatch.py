"""The WeChat poll loop keeps polling while a turn runs.

A dispatch is a whole agent turn. The poll loop used to await it, so
``getupdates`` was not called again until the turn ended: a ``/stop`` for that
turn was not even fetched, and every other sender waited behind it. The loop now
accepts each message on its own task (dedup, authorization, the reply-context
write, in arrival order) and runs the dispatch in another, registered in the
client's ``_handler_tasks`` like the other channels' turn tasks.

The transport and the dispatcher are real. iLink, the sessions and the provider
are fakes; every wait is on an event, so no test here sleeps out a delay.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_weixin_dispatch import FakeClient, FakeEvent, FakeProvider, FakeSessions, _make

from kiro_crew.messaging.driver import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.testing.wait import await_until
from kiro_crew.weixin.client import ITEM_TEXT, ContextTokenStore
from kiro_crew.weixin.transport import WeixinTransport


def _envelope(user: str, text: str, message_id: int) -> dict[str, Any]:
    return {
        "from_user_id": user,
        "message_id": message_id,
        "item_list": [{"type": ITEM_TEXT, "text_item": {"text": text}}],
    }


class _ILink(FakeClient):
    """iLink stand-in: ``getupdates`` hands out the batches the test offers."""

    def __init__(self) -> None:
        super().__init__()
        self._handler_tasks: set[asyncio.Task[Any]] = set()
        self._poll_task: asyncio.Task[Any] | None = None
        self._batches: asyncio.Queue[list[dict[str, Any]]] = asyncio.Queue()
        self.polls = 0
        self.polling = asyncio.Event()

    def offer(self, *envelopes: dict[str, Any]) -> None:
        self._batches.put_nowait(list(envelopes))

    async def get_updates(self, _sync_buf: str) -> dict[str, Any]:
        self.polls += 1
        self.polling.set()
        msgs = await self._batches.get()
        return {"ret": 0, "msgs": msgs, "get_updates_buf": f"cursor-{self.polls}"}


class _HeldProvider(FakeProvider):
    """A turn that runs until it is cancelled or the test lets it finish."""

    def __init__(self) -> None:
        super().__init__(reply="finished in full")
        self.started = asyncio.Event()
        self.may_finish = asyncio.Event()
        self.stopped = asyncio.Event()
        self.active = False

    async def stream(self, message: str):
        self.prompts.append(message)
        self.active = True
        self.started.set()
        try:
            done = asyncio.ensure_future(self.may_finish.wait())
            stop = asyncio.ensure_future(self.stopped.wait())
            try:
                await asyncio.wait({done, stop}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                done.cancel()
                stop.cancel()
            reply = "stopped early" if self.stopped.is_set() else self.reply
            yield FakeEvent(EVENT_TEXT_CHUNK, reply)
            yield FakeEvent(EVENT_COMPLETE)
        finally:
            self.active = False

    def has_active_turn(self) -> bool:
        return self.active

    async def cancel(self, *, wait_ack_timeout: float = 0.0) -> str:
        self.cancelled.append(wait_ack_timeout)
        if not self.active:
            return "no_turn"
        self.stopped.set()
        return "acked"


class _PerUserSessions(FakeSessions):
    """One held provider per session key, busy from acquire to release."""

    def __init__(self) -> None:
        super().__init__()
        self.providers: dict[str, _HeldProvider] = {}
        self.live: set[str] = set()

    def _provider(self, key: str) -> _HeldProvider:
        return self.providers.setdefault(key, _HeldProvider())

    def is_busy(self, key: str) -> bool:
        return key in self.live

    async def get_or_create(self, key, agent=None, channel_id=None, start_priority=None):
        self.live.add(key)
        return self._provider(key), True, False

    def get_provider(self, key: str) -> _HeldProvider:
        return self._provider(key)

    def release(self, key: str) -> None:
        self.live.discard(key)
        super().release(key)

    def provider_of(self, user: str) -> _HeldProvider:
        (provider,) = (p for key, p in self.providers.items() if user in key)
        return provider


class _Channel:
    """A real transport and dispatcher on a fake iLink, with the poll loop running."""

    def __init__(self, tmp_path: Any, dispatch: Any = None) -> None:
        self.dispatcher, _unused, _ = _make(tmp_path)
        self.sessions = _PerUserSessions()
        self.dispatcher.sessions = self.sessions
        self.ilink = _ILink()
        self.dispatcher.client = self.ilink
        self.transport = WeixinTransport(
            self.ilink,
            account_id="acct1",
            ctx_store=ContextTokenStore(str(tmp_path)),
            dm_policy="open",
            dispatch=dispatch or self.dispatcher.handle_message,
        )
        self.dispatcher.transport = self.transport
        self.transport._running = True
        self.poll = asyncio.create_task(self.transport._poll_loop())

    async def turn_started(self, user: str) -> _HeldProvider:
        async def _wait() -> _HeldProvider:
            while not any(user in key for key in self.sessions.providers):
                await asyncio.sleep(0)
            provider = self.sessions.provider_of(user)
            await provider.started.wait()
            return provider

        return await await_until(asyncio.ensure_future(_wait()), what=f"{user}'s turn starting")

    async def idle(self) -> None:
        """Every dispatch the loop started has finished."""

        async def _wait() -> None:
            while self.transport._dispatch_tasks:
                await asyncio.sleep(0)

        await await_until(asyncio.ensure_future(_wait()), what="the dispatches finishing")

    async def close(self) -> None:
        self.transport._running = False
        self.poll.cancel()
        await asyncio.gather(self.poll, return_exceptions=True)

    def texts_to(self, user: str) -> list[str]:
        return [sent["text"] for sent in self.ilink.sent if sent["to"] == user]


@pytest.mark.asyncio
async def test_stop_reaches_the_turn_it_is_meant_to_stop(tmp_path: Any) -> None:
    channel = _Channel(tmp_path)
    try:
        channel.ilink.offer(_envelope("userA", "run the long job", 1))
        provider = await channel.turn_started("userA")

        channel.ilink.offer(_envelope("userA", "/stop", 2))
        await await_until(provider.stopped, what="/stop cancelling the running turn")
        await channel.idle()

        assert provider.cancelled != []
        assert len(provider.prompts) == 1  # /stop started no turn of its own
        replies = channel.texts_to("userA")
        assert "finished in full" not in replies
        assert not any("没有正在生成" in text for text in replies)
    finally:
        await channel.close()


@pytest.mark.asyncio
async def test_a_second_sender_is_served_while_the_first_turn_runs(tmp_path: Any) -> None:
    channel = _Channel(tmp_path)
    try:
        channel.ilink.offer(_envelope("userA", "run the long job", 1))
        first = await channel.turn_started("userA")

        channel.ilink.offer(_envelope("userB", "hello", 2))
        second = await channel.turn_started("userB")

        assert first.active and second.active
        second.may_finish.set()
        await await_until(
            asyncio.ensure_future(_until(lambda: channel.texts_to("userB"))),
            what="userB's reply",
        )
        assert channel.texts_to("userB") == ["finished in full"]
        assert first.active and channel.texts_to("userA") == []
    finally:
        first.may_finish.set()
        await channel.close()


async def _until(ready: Any) -> None:
    while not ready():
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_the_loop_polls_again_before_the_turn_ends(tmp_path: Any) -> None:
    channel = _Channel(tmp_path)
    try:
        channel.ilink.offer(_envelope("userA", "run the long job", 1))
        provider = await channel.turn_started("userA")
        await await_until(
            asyncio.ensure_future(_until(lambda: channel.ilink.polls >= 2)),
            what="the next getupdates going out",
        )
        assert provider.active
        # the running turn is what the gateway's census and restart drain read
        running = [task for task in channel.ilink._handler_tasks if task is not channel.poll]
        assert len(running) == 1 and not running[0].done()
    finally:
        provider.may_finish.set()
        await channel.close()


@pytest.mark.asyncio
async def test_cancelling_the_poll_task_ends_its_turns_and_waits_for_their_cleanup(
    tmp_path: Any,
) -> None:
    released = asyncio.Event()
    cleaning = asyncio.Event()

    async def dispatch(_msg: Any) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # A turn's cleanup takes loop turns of its own, and it is what hands
            # the session permit back.
            cleaning.set()
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            released.set()
            raise

    channel = _Channel(tmp_path, dispatch=dispatch)
    channel.ilink.offer(_envelope("userA", "run the long job", 1))
    await await_until(
        asyncio.ensure_future(_until(lambda: channel.transport._dispatch_tasks)),
        what="the dispatch starting",
    )

    channel.poll.cancel()
    await asyncio.gather(channel.poll, return_exceptions=True)

    assert channel.poll.cancelled()
    assert cleaning.is_set() and released.is_set()
    assert channel.transport._dispatch_tasks == set()
    assert channel.ilink._handler_tasks == set()


@pytest.mark.asyncio
async def test_a_failing_dispatch_costs_only_its_own_message(tmp_path: Any) -> None:
    served: list[str] = []

    async def dispatch(msg: Any) -> None:
        if msg.user_id == "u2":
            raise RuntimeError("simulated dispatch failure")
        served.append(msg.user_id)

    channel = _Channel(tmp_path, dispatch=dispatch)
    try:
        channel.ilink.offer(
            _envelope("u1", "a", 1), _envelope("u2", "b", 2), _envelope("u3", "c", 3)
        )
        await await_until(asyncio.ensure_future(_until(lambda: len(served) == 2)), what="the batch")
        await channel.idle()
        # started in arrival order, and the loop is still polling
        assert served == ["u1", "u3"]
        assert not channel.poll.done()
    finally:
        await channel.close()


@pytest.mark.asyncio
async def test_receive_still_awaits_its_dispatch_for_a_direct_caller(tmp_path: Any) -> None:
    finished: list[str] = []

    async def dispatch(msg: Any) -> None:
        await asyncio.sleep(0)
        finished.append(msg.text)

    channel = _Channel(tmp_path, dispatch=dispatch)
    try:
        await channel.transport.receive(_envelope("userA", "direct", 1))
        assert finished == ["direct"]
        assert channel.transport._dispatch_tasks == set()
    finally:
        await channel.close()


@pytest.mark.asyncio
async def test_close_ends_a_turn_that_outlived_a_dead_poll_loop() -> None:
    """A poll loop that ended on its own cancels nothing, so its turns run on.
    ``close()`` ends them before it closes the session they send through."""
    from kiro_crew.weixin.client import WeixinClient

    client = WeixinClient(token="t", base_url="https://example.invalid")
    cleaned_up = asyncio.Event()

    async def turn() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await asyncio.sleep(0)
            cleaned_up.set()
            raise

    async def dead_poll() -> None:
        return None

    running = asyncio.create_task(turn())
    client._handler_tasks.add(running)
    running.add_done_callback(client._handler_tasks.discard)
    client._poll_task = asyncio.create_task(dead_poll())
    await asyncio.sleep(0)

    await client.close()

    assert running.cancelled() and cleaned_up.is_set()
    assert client._handler_tasks == set()
