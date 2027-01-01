"""Messages sent to one Teams chat reach the agent in the order they were sent, files included.

Teams hands the bot a link, so a file message spends seconds in the download. A person
who sends a log and then types "what is wrong in it?" must not have the text start its
own turn first. The text waits until the file's turn holds the session, then queues
behind it. These tests run the real turn pipeline over a session double whose lease is
a real lock.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from dataclasses import replace

import pytest
from test_teams_dispatch import (
    _EMAIL,
    _FILE_UPLOAD,
    FakeClient,
    FakeCtx,
    FakeProvider,
    FakeSessions,
    _cfg,
    _dispatcher,
    _inbound,
)

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.messaging.commands import STOP_REPLY_COMPACTING
from kiro_crew.messaging.queue_drain import reset_drains
from kiro_crew.teams.cards import DECISION_APPROVE, KIND_APPROVAL, KIND_SESSION
from kiro_crew.teams.session_resume import RoutingDecision
from kiro_crew.teams.transport_dispatch import _LINE_FULL, _MAX_WAITING
from kiro_crew.testing.wait import async_wait_until, await_until, finished, until_parked

_LOG_TEXT = "disk full on volume seven"


class _Provider(FakeProvider):
    """Records each prompt; it has a turn to steer only while it streams."""

    def __init__(self) -> None:
        super().__init__(
            [AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok"), AcpEvent(kind=EVENT_COMPLETE)]
        )
        self.active_turn = False
        self.prompts: list[str] = []
        self.answer = asyncio.Event()
        self.answer.set()

    async def stream(self, message: str):
        self.prompts.append(message)
        self.active_turn = True
        try:
            await await_until(self.answer, what="the test to let the answer out")
            for event in self._events:
                yield event
        finally:
            self.active_turn = False


class _LeasedSessions(FakeSessions):
    """One real lease per session key, as the session manager keeps."""

    def __init__(self, provider: _Provider) -> None:
        super().__init__(provider, is_new=False)
        self._leases: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self.stops = 0
        self.queues = defaultdict(list)

    async def get_or_create(self, key, **kwargs):
        await self._leases[key].acquire()
        return await super().get_or_create(key, **kwargs)

    def release(self, key) -> None:
        self._leases[key].release()
        super().release(key)

    def is_busy(self, key) -> bool:
        return self._leases[key].locked()

    def enqueue(self, key, msg_ts, text, *, force=False, **kwargs) -> bool:
        if not force and not self.is_busy(key):
            return False
        return super().enqueue(key, msg_ts, text, force=True, **kwargs)

    def stop_generation(self, _key) -> int:
        return self.stops

    def note_stop(self, _key) -> None:
        self.stops += 1


class _SlowClient(FakeClient):
    """A file download that waits for the test, then serves or fails."""

    def __init__(self, error: Exception | None = None) -> None:
        super().__init__()
        self.started = asyncio.Event()
        self.finish = asyncio.Event()
        self.downloads = 0
        self._error = error

    async def download_inbound_file(self, url, dest, *, authenticated=False) -> None:
        self.downloads += 1
        self.started.set()
        await await_until(self.finish, what="the test to let the download finish")
        if self._error is not None:
            raise self._error
        with open(dest, "w", encoding="utf-8") as fh:
            fh.write(_LOG_TEXT)


@pytest.fixture(autouse=True)
def _no_drain_left_behind():
    yield
    # A queued text schedules a process-wide retry of the drain.
    reset_drains()


def _setup(error: Exception | None = None):
    provider = _Provider()
    sessions = _LeasedSessions(provider)
    client = _SlowClient(error)
    cfg = _cfg()
    # A text let in while the file's turn streams is queued, never steered into it: with two
    # people listed, neither is the owner, whose messages steer.
    cfg.messaging.queue_mode = "queue"
    d = _dispatcher(sessions, FakeCtx(), client, cfg=cfg)
    d._allowed_emails = frozenset({_EMAIL, "sam@example.com"})
    return provider, sessions, client, d


def _waiting(d) -> int:
    """How many messages of the first chat wait behind its download."""
    line = getattr(d, "_lines", {}).get("CONV")
    return len(getattr(line, "_waiters", None) or ())


async def _parked(d, count: int = 1) -> None:
    """Wait until *count* messages of the first chat wait behind its download."""
    line = d._lines.get("CONV")
    assert line is not None, "the file's message holds no line"
    await until_parked(line, count=count)


async def _prompted(d, sessions, provider, count: int) -> None:
    """Wait until *count* prompts ran and the chat is free.

    The file's turn or a retry of the drain in the background runs a queued text, so the
    messages' own tasks can end first.
    """
    key = d._session_key(_EMAIL)
    await async_wait_until(lambda: len(provider.prompts) >= count and not sessions.is_busy(key))


@pytest.mark.asyncio
@pytest.mark.parametrize("follow_up", ["what is wrong in it?", "总结一下 🙂"])
@pytest.mark.parametrize(
    ("error", "file_outcome"),
    [(None, _LOG_TEXT), (ValueError("status 500"), "[Attachment log.txt — status 500]")],
    ids=["downloaded", "failed"],
)
async def test_a_text_sent_during_a_download_runs_after_the_file(
    follow_up: str, error: Exception | None, file_outcome: str
) -> None:
    provider, sessions, client, d = _setup(error)

    file_message = asyncio.create_task(
        d.handle_message(_inbound("here is the log", attachments=[_FILE_UPLOAD]))
    )
    await await_until(client.started, what="the download to start")
    text_message = asyncio.create_task(d.handle_message(_inbound(follow_up)))
    # Either it waits behind the file, or it has wrongly run already.
    await async_wait_until(lambda: text_message.done() or bool(_waiting(d)))
    client.finish.set()
    await await_until(asyncio.gather(file_message, text_message), what="both messages")
    await _prompted(d, sessions, provider, 2)

    assert len(provider.prompts) == 2
    assert provider.prompts[0].startswith("here is the log")
    assert file_outcome in provider.prompts[0]
    assert provider.prompts[1] == follow_up
    assert provider.steered == []


@pytest.mark.asyncio
async def test_a_download_does_not_hold_back_another_chat() -> None:
    provider, _sessions, client, d = _setup()

    file_message = asyncio.create_task(
        d.handle_message(_inbound("here is the log", attachments=[_FILE_UPLOAD]))
    )
    await await_until(client.started, what="the download to start")
    other = replace(_inbound("hello", "sam@example.com"), conversation_id="CONV-SAM")
    await finished(d.handle_message(other), "the other chat")

    assert provider.prompts == ["hello"], "answered while the first chat still downloads"
    client.finish.set()
    await await_until(file_message, what="the file message")
    assert len(provider.prompts) == 2


@pytest.mark.asyncio
async def test_messages_waiting_behind_a_download_keep_their_order() -> None:
    provider, sessions, client, d = _setup()
    provider.answer.clear()
    sent = [asyncio.create_task(d.handle_message(_inbound("log", attachments=[_FILE_UPLOAD])))]
    await await_until(client.started, what="the download to start")
    for count, text in enumerate(["one", "two", "three"], start=1):
        sent.append(asyncio.create_task(d.handle_message(_inbound(text))))
        await _parked(d, count)
    client.finish.set()
    queue = sessions.queues[d._session_key(_EMAIL)]
    await async_wait_until(lambda: len(queue) == 3)
    assert [text for _, text, _ in queue] == ["one", "two", "three"]
    provider.answer.set()
    await await_until(asyncio.gather(*sent), what="every message")
    await async_wait_until(lambda: "three" in provider.prompts[-1])
    await _prompted(d, sessions, provider, 2)

    assert provider.prompts[0].startswith("log") and _LOG_TEXT in provider.prompts[0]
    assert "\n\n".join(provider.prompts[1:]) == "one\n\ntwo\n\nthree"
    assert d._lines.get("CONV") is None, "no line is kept once the chat is quiet"


@pytest.mark.asyncio
async def test_a_stop_during_a_download_drops_the_file_and_what_waits() -> None:
    provider, sessions, client, d = _setup()
    file_message = asyncio.create_task(
        d.handle_message(_inbound("here is the log", attachments=[_FILE_UPLOAD]))
    )
    await await_until(client.started, what="the download to start")
    text_message = asyncio.create_task(d.handle_message(_inbound("what is wrong in it?")))
    await _parked(d)
    await finished(d.handle_message(_inbound("/stop")), "the /stop message")
    client.finish.set()
    await await_until(asyncio.gather(file_message, text_message), what="both messages")

    assert provider.prompts == []
    await finished(d.handle_message(_inbound("next")), "a message sent after the stop")
    assert provider.prompts == ["next"]
    assert not sessions.is_busy(d._session_key(_EMAIL))


@pytest.mark.asyncio
async def test_a_channel_denied_while_a_text_waits_runs_neither(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider, _sessions, client, d = _setup()
    allowed = [True]

    async def _permitted(_channel, **_kw) -> bool:
        return allowed[0]

    for module in ("messaging.dispatch", "teams.transport_dispatch"):
        monkeypatch.setattr(f"kiro_crew.{module}.inbound_permitted", _permitted)
    file_message = asyncio.create_task(
        d.handle_message(_inbound("here is the log", attachments=[_FILE_UPLOAD]))
    )
    await await_until(client.started, what="the download to start")
    text_message = asyncio.create_task(d.handle_message(_inbound("what is wrong in it?")))
    await _parked(d)
    allowed[0] = False
    client.finish.set()
    await await_until(asyncio.gather(file_message, text_message), what="both messages")

    assert provider.prompts == [] and client.sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("roster", "runs"),
    [("someone@example.com", False), ("object-id-1", True)],
    ids=["taken off", "still listed by object id"],
)
async def test_a_waiting_command_runs_only_while_its_sender_is_listed(
    roster: str, runs: bool
) -> None:
    _provider, _sessions, client, d = _setup()
    file_message = asyncio.create_task(
        d.handle_message(_inbound("here is the log", attachments=[_FILE_UPLOAD]))
    )
    await await_until(client.started, what="the download to start")
    key = d._session_key(_EMAIL)
    new = replace(_inbound("/new"), aad_object_id="Object-Id-1")
    new_message = asyncio.create_task(d.handle_message(new))
    await _parked(d)
    d._allowed_emails = frozenset({roster})
    client.finish.set()
    await await_until(asyncio.gather(file_message, new_message), what="both messages")

    assert (d._session_key(_EMAIL) != key) is runs


@pytest.mark.asyncio
@pytest.mark.parametrize("resumed", [False, True], ids=["native", "resumed"])
async def test_a_channel_denied_before_a_busy_retry_fetches_nothing(
    monkeypatch: pytest.MonkeyPatch, resumed: bool
) -> None:
    provider, sessions, client, d = _setup()
    client.finish.set()
    key = "dashboard:chat-1" if resumed else d._session_key(_EMAIL)
    if resumed:

        async def _route(*_args) -> RoutingDecision:
            return RoutingDecision(resumed_key=key)

        monkeypatch.setattr(d._session_resume, "route", _route)
    allowed = [True]

    async def _permitted(_channel, **_kw) -> bool:
        return allowed[0]

    async def _turn_ends_and_channel_is_denied(*_args) -> bool:
        allowed[0] = False
        sessions.release(key)
        return False

    for module in ("messaging.dispatch", "teams.transport_dispatch"):
        monkeypatch.setattr(f"kiro_crew.{module}.inbound_permitted", _permitted)
    monkeypatch.setattr(d, "_enqueue_with_receipt", _turn_ends_and_channel_is_denied)
    await sessions.get_or_create(key, agent="kirocrew", channel_id="CONV")
    await finished(d.handle_message(_inbound("log", attachments=[_FILE_UPLOAD])), "the file")

    assert client.downloads == 0
    assert provider.prompts == []


@pytest.mark.asyncio
async def test_a_cancelled_download_lets_the_next_message_in() -> None:
    provider, _sessions, client, d = _setup()
    file_message = asyncio.create_task(
        d.handle_message(_inbound("here is the log", attachments=[_FILE_UPLOAD]))
    )
    await await_until(client.started, what="the download to start")
    text_message = asyncio.create_task(d.handle_message(_inbound("hello")))
    await _parked(d)
    file_message.cancel()
    await await_until(
        asyncio.gather(file_message, text_message, return_exceptions=True), what="both messages"
    )

    assert file_message.cancelled()
    assert provider.prompts == ["hello"]


@pytest.mark.asyncio
async def test_a_hook_answer_to_a_file_lets_the_next_message_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider, _sessions, client, d = _setup()
    monkeypatch.setattr(
        "kiro_crew.messaging.dispatch.hook_auto_reply",
        lambda _ctx, text: "received" if _LOG_TEXT in text else None,
    )
    file_message = asyncio.create_task(
        d.handle_message(_inbound("here is the log", attachments=[_FILE_UPLOAD]))
    )
    await await_until(client.started, what="the download to start")
    text_message = asyncio.create_task(d.handle_message(_inbound("what is wrong in it?")))
    await _parked(d)
    client.finish.set()
    await await_until(asyncio.gather(file_message, text_message), what="both messages")

    assert provider.prompts == ["what is wrong in it?"]
    assert client.sent[0][1] == "received"


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["during the download", "after it"])
async def test_a_turn_that_took_the_session_meanwhile_does_not_hold_the_line(
    monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    provider, sessions, client, d = _setup()
    key = d._session_key(_EMAIL)
    other = sessions._leases[key]  # a dashboard turn's hold on this session

    taken = when == "during the download"

    async def _restricted(_key) -> bool:
        nonlocal taken
        if not taken:
            taken = True
            await other.acquire()
        return False

    monkeypatch.setattr(d, "_session_restricted", _restricted)
    file_message = asyncio.create_task(
        d.handle_message(_inbound("here is the log", attachments=[_FILE_UPLOAD]))
    )
    await await_until(client.started, what="the download to start")
    text_message = asyncio.create_task(d.handle_message(_inbound("what is wrong in it?")))
    await _parked(d)
    if when == "during the download":
        await other.acquire()
    client.finish.set()
    await async_wait_until(lambda: len(sessions.queues[key]) == 1)
    assert provider.prompts == [], "both wait for the dashboard turn, the text in the queue"
    other.release()
    await await_until(asyncio.gather(file_message, text_message), what="both messages")
    await _prompted(d, sessions, provider, 2)

    assert _LOG_TEXT in provider.prompts[0]
    assert provider.prompts[1:] == ["what is wrong in it?"]


@pytest.mark.asyncio
async def test_new_keeps_its_place_behind_a_download() -> None:
    provider, _sessions, client, d = _setup()
    file_message = asyncio.create_task(
        d.handle_message(_inbound("here is the log", attachments=[_FILE_UPLOAD]))
    )
    await await_until(client.started, what="the download to start")
    new = asyncio.create_task(d.handle_message(_inbound("/new")))
    await _parked(d)
    assert d._conv.current_gen(_EMAIL) == 0
    client.finish.set()
    await await_until(asyncio.gather(file_message, new), what="both messages")

    assert d._conv.current_gen(_EMAIL) == 1
    assert len(provider.prompts) == 1


@pytest.mark.asyncio
async def test_a_declined_stop_drops_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    provider, _sessions, client, d = _setup()

    monkeypatch.setattr("kiro_crew.messaging.commands.compaction_in_flight", lambda *_args: True)
    file_message = asyncio.create_task(
        d.handle_message(_inbound("here is the log", attachments=[_FILE_UPLOAD]))
    )
    await await_until(client.started, what="the download to start")
    await finished(d.handle_message(_inbound("/stop")), "the /stop message")
    assert client.sent[-1][1] == STOP_REPLY_COMPACTING
    client.finish.set()
    await await_until(file_message, what="the file message")

    assert len(provider.prompts) == 1


@pytest.mark.asyncio
async def test_a_full_line_tells_the_sender_to_send_again() -> None:
    provider, _sessions, client, d = _setup()
    sent = [asyncio.create_task(d.handle_message(_inbound("log", attachments=[_FILE_UPLOAD])))]
    await await_until(client.started, what="the download to start")
    for count in range(1, _MAX_WAITING + 1):
        sent.append(asyncio.create_task(d.handle_message(_inbound(f"text {count}"))))
        await _parked(d, count)
    await finished(d.handle_message(_inbound("one too many")), "the refused message")
    assert [body for _, body, _ in client.sent] == [_LINE_FULL]
    client.finish.set()
    await await_until(asyncio.gather(*sent), what="every message")

    assert not any("one too many" in prompt for prompt in provider.prompts)
    assert d.waiting == 0


@pytest.mark.asyncio
async def test_a_stop_while_a_waiting_text_is_routed_drops_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider, _sessions, client, d = _setup()
    routing, go_on = asyncio.Event(), asyncio.Event()
    real_route = d._session_resume.route
    routed = 0

    async def _route(*args):
        nonlocal routed
        routed += 1
        if routed == 2:  # the file's own, then the waiting text's
            routing.set()
            await await_until(go_on, what="the test to let the routing finish")
        return await real_route(*args)

    monkeypatch.setattr(d._session_resume, "route", _route)
    file_message = asyncio.create_task(
        d.handle_message(_inbound("here is the log", attachments=[_FILE_UPLOAD]))
    )
    await await_until(client.started, what="the download to start")
    text_message = asyncio.create_task(d.handle_message(_inbound("what is wrong in it?")))
    await _parked(d)
    client.finish.set()
    await await_until(routing, what="the text to be routed")
    await finished(d.handle_message(_inbound("/stop")), "the /stop message")
    go_on.set()
    await await_until(asyncio.gather(file_message, text_message), what="both messages")

    assert "what is wrong in it?" not in provider.prompts


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("value", "waits"),
    [
        ({"kc": KIND_SESSION, "nonce": "n", "index": "0"}, True),
        ({"kc": KIND_APPROVAL, "rid": "r", "nonce": "n", "decision": DECISION_APPROVE}, False),
    ],
    ids=["session-pick", "approval"],
)
async def test_only_a_session_pick_waits_for_a_download(
    monkeypatch: pytest.MonkeyPatch, value: dict, waits: bool
) -> None:
    _provider, _sessions, client, d = _setup()
    pressed: list[dict] = []

    async def _press(inbound) -> None:
        pressed.append(inbound.card_value)

    monkeypatch.setattr(d, "_handle_card_action", _press)
    file_message = asyncio.create_task(
        d.handle_message(_inbound("here is the log", attachments=[_FILE_UPLOAD]))
    )
    await await_until(client.started, what="the download to start")
    press = asyncio.create_task(d.handle_message(replace(_inbound(""), card_value=value)))
    if waits:
        await _parked(d)
        assert pressed == []
    else:
        await finished(press, "the approval press")
        assert pressed == [value]
    client.finish.set()
    await await_until(asyncio.gather(file_message, press), what="both")
    assert pressed == [value]


@pytest.mark.asyncio
async def test_a_stop_covers_a_command_that_waits() -> None:
    provider, _sessions, client, d = _setup()
    file_message = asyncio.create_task(
        d.handle_message(_inbound("here is the log", attachments=[_FILE_UPLOAD]))
    )
    await await_until(client.started, what="the download to start")
    new = asyncio.create_task(d.handle_message(_inbound("/new")))
    await _parked(d)
    await finished(d.handle_message(_inbound("/stop")), "the /stop message")
    client.finish.set()
    await await_until(asyncio.gather(file_message, new), what="both messages")

    assert provider.prompts == []
    assert d._conv.current_gen(_EMAIL) == 0
