"""A message of ``POST /v1/crew/chats/{chat_id}/messages`` to a busy chat, in each state
its turn can be in, beside the same message typed in the dashboard's composer.

``crew`` and its engine double are those of ``test_crew_api_chat_send``. A row of
:data:`TABLE` says what becomes of the running turn, of what it waits on and of the
message; both senders must give the same row.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock

import pytest
from test_crew_api_chat_send import KEY, crew  # noqa: F401 - the fixture

from kiro_crew.dashboard import crew_api_chat_send as send
from kiro_crew.dashboard import crew_api_chat_stream as stream
from kiro_crew.dashboard import crew_api_chat_stream_route as stream_route
from kiro_crew.dashboard import responsive_chat
from kiro_crew.testing.wait import async_wait_until, await_until

TEXT = "go left"


@dataclass(frozen=True)
class _Row:
    #: The answer's ``status``.
    status: str
    #: The turn ``response_id`` names: ``first`` is the running one, ``next`` the one after.
    turn: str | None
    #: The turn whose ``crew.message_ids`` names the message.
    listed: str | None
    #: The running turn is stopped: ``at once``, or ``later`` once the steer's grace is over.
    stopped: str | None = None
    #: How often the text is written to the running turn, and how often a turn starts on it.
    steers: int = 0
    prompts: int = 0
    #: The approval or question the turn waits on is still open after the send.
    open: bool | None = None


TABLE = {
    ("chat", "idle"): _Row("started", "next", "next", prompts=1),
    ("chat", "confirms"): _Row("steered", "first", None, steers=1),
    ("chat", "never confirms"): _Row("steered", "first", None, steers=1, prompts=1),
    ("chat", "cannot join"): _Row("queued", None, "next", prompts=1),
    ("chat", "approval"): _Row("steered", "first", None, steers=1, open=False),
    ("chat", "question"): _Row("steered", "first", None, steers=1, open=True),
    ("bot", "idle"): _Row("started", "next", "next", prompts=1),
    ("bot", "confirms"): _Row("steered", "first", None, steers=1),
    ("bot", "never confirms"): _Row(
        "steered", "first", "next", stopped="later", steers=1, prompts=1
    ),
    ("bot", "cannot join"): _Row("started", "next", "next", stopped="at once", prompts=1),
    ("bot", "approval"): _Row("queued", None, "next", prompts=1, open=True),
    ("bot", "question"): _Row("queued", None, "next", prompts=1, open=True),
}


class _Busy:
    """One chat with a turn in *state*, and what happens to it."""

    def __init__(self, made: Any, monkeypatch: pytest.MonkeyPatch, kind: str, state: str) -> None:
        self.crew, self.state = made, state
        self.slot = made.bots_chat(monkeypatch) if kind == "bot" else made.chat()[0]
        self.turns: list[stream._Turn] = []
        self.stops = 0
        self.grace = asyncio.Event()
        self.asked: asyncio.Future[Any] | None = None
        real = stream.open_turn

        def _open(app_state: Any, slot: Any, *args: Any) -> None:
            real(app_state, slot, *args)
            record = stream.running(app_state, slot.key)
            assert record is not None
            self.turns.append(record)

        async def _sleep(_seconds: float) -> None:
            await self.grace.wait()

        async def _cancel(_key: str, owner: asyncio.Task, **_kwargs: Any) -> str:
            self.stops += 1
            made.engine.stop_reason = "cancelled"
            made.engine.go.set()
            await asyncio.wait({owner})
            return "acked"

        monkeypatch.setattr(stream, "open_turn", _open)
        monkeypatch.setattr(responsive_chat, "_grace_sleep", _sleep)
        made.state.sessions.cancel_owned_turn = AsyncMock(side_effect=_cancel)

    async def start(self) -> None:
        if self.state == "idle":
            return
        await self.crew.running(self.slot)
        self.crew.takes_steers(self.slot)
        client = self.slot._acp_client
        client.supports_steer = self.state != "cannot join"
        client.has_active_turn = lambda: not self.crew.engine.go.is_set()
        client.awaiting_permission = False
        if self.state == "approval":
            self.asked = asyncio.get_running_loop().create_future()
            self.slot._approval_futures["r1"] = self.asked
        elif self.state == "question":
            self.slot._question_pending["q1"] = {"blocking": True}

    async def send(self, who: str) -> dict[str, Any]:
        if who == "api":
            return await self.crew.post(self.crew.id_of(self.slot), {"text": TEXT})
        bots = bool(self.slot.mode)
        body = {
            "message": TEXT,
            "slot": self.slot.key,
            "meta": {"sendId": "s-composer"},
            # useChatPaneSend.ts: ``responsive`` alone in a Bot's chat, else ``steer`` while busy.
            **({"responsive": True} if bots else {"steer": self.slot.turn_running}),
        }
        resp = await self.crew.http.post("/api/chat?ws=1", json=body)
        assert resp.status == 200, await resp.text()
        await resp.read()
        return {}

    @property
    def still_open(self) -> bool | None:
        if self.asked is not None:
            return not self.asked.done()
        return bool(self.slot._question_pending) if self.state == "question" else None

    async def finish(self) -> None:
        """End what the turn waits on, then every turn."""
        if self.state == "confirms" or self.still_open is not None and not self.slot._queue:
            for held in ("_pending_steers", "_steer_delivery_ids", "_steer_send_ids"):
                getattr(self.slot, held).clear()
        grace = responsive_chat.turn_state(self.slot).grace
        self.grace.set()
        if grace is not None:
            await await_until(grace)
        if self.asked is not None and not self.asked.done():
            self.asked.set_result("rejected")
        self.slot._approval_futures.clear()
        self.slot._question_pending.clear()
        await self.crew.settle(self.slot)


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["api", "composer"])
@pytest.mark.parametrize(("kind", "state"), TABLE, ids=lambda value: value.replace(" ", "-"))
async def test_what_becomes_of_the_turn_and_the_message(
    crew, monkeypatch, kind, state, who  # noqa: F811
) -> None:
    row = TABLE[kind, state]
    busy = _Busy(crew, monkeypatch, kind, state)
    await busy.start()
    sent = await busy.send(who)
    stopped_at_once, still_open = busy.stops, busy.still_open
    await busy.finish()

    assert (stopped_at_once, busy.stops) == {None: (0, 0), "at once": (1, 1), "later": (0, 1)}[
        row.stopped
    ]
    assert still_open is row.open
    assert [TEXT in steer for steer in crew.engine.steers] == [True] * row.steers
    assert sum(TEXT in prompt for prompt in crew.engine.prompts) == row.prompts
    # The reply so far and the owner's words stay in the chat.
    kept = [m["content"] for m in busy.slot.messages if m["role"] in ("user", "assistant")]
    assert TEXT in kept and "ok" in kept
    if who == "composer":
        return
    turns = dict(zip(["next"] if state == "idle" else ["first", "next"], busy.turns))
    named = turns[row.turn].response_id if row.turn else None
    assert (sent["status"], sent["response_id"]) == (row.status, named)
    listed = [name for name, turn in turns.items() if sent["id"] in turn.message_ids]
    assert listed == ([row.listed] if row.listed else [])


async def _events(http: Any, chat: str) -> list[dict[str, Any]]:
    """Every event of the chat's running turn, to the end of its stream."""
    resp = await http.get(stream_route.PATH.replace("{chat_id}", chat))
    assert resp.status == 200, await resp.text()
    raw = (await await_until(asyncio.ensure_future(resp.read()), what="the stream's end")).decode()
    return [json.loads(line[6:]) for line in raw.splitlines() if line.startswith("data: {")]


@pytest.mark.asyncio
async def test_a_steer_that_stops_a_bots_turn_is_found_on_the_next_one(
    crew, monkeypatch  # noqa: F811
) -> None:
    """The client holds the ``response_id`` of a turn that is then stopped: that turn's
    stream ends as a cancelled one does, and the next one's names the message."""
    busy = _Busy(crew, monkeypatch, "bot", "never confirms")
    await busy.start()
    chat = crew.id_of(busy.slot)
    old = asyncio.ensure_future(_events(crew.http, chat))
    book = stream.book(crew.state)
    assert book is not None
    await async_wait_until(lambda: book.readers == 1)
    sent = await busy.send("api")
    crew.engine.held = asyncio.Event()
    grace = responsive_chat.turn_state(busy.slot).grace
    assert grace is not None
    busy.grace.set()
    await await_until(grace)
    ended = await old
    assert {e["response"]["id"] for e in ended if "response" in e} == {sent["response_id"]}
    assert ended[-1]["type"] == "response.incomplete"
    assert ended[-1]["response"]["crew"]["message_ids"] == []
    await async_wait_until(lambda: len(busy.turns) == 2)
    new = asyncio.ensure_future(_events(crew.http, chat))
    await async_wait_until(lambda: book.readers == 1)
    crew.engine.held.set()
    events = await new
    assert events[0]["response"]["id"] == busy.turns[1].response_id != sent["response_id"]
    assert events[-1]["type"] == "response.completed"
    assert events[-1]["response"]["crew"]["message_ids"] == [sent["id"]]
    await crew.settle(busy.slot)
    assert sum(TEXT in prompt for prompt in crew.engine.prompts) == 1
    assert [m["content"] for m in busy.slot.messages if m["role"] == "user"] == ["typed", TEXT]


@pytest.mark.asyncio
@pytest.mark.parametrize("before", ["queued", "accepted"])
async def test_a_turn_that_opens_during_the_last_save_is_named(
    crew, monkeypatch, before  # noqa: F811
) -> None:
    """The message waits in the queue, or no turn opened in time, and its turn opens while
    the answer saves the chat the last time: the answer names that turn."""
    slot, chat = crew.chat()
    opened: list[stream._Turn] = []
    real_open, real_stored = stream.open_turn, send._stored
    calls: list[str] = []

    def _open(state: Any, found: Any, *args: Any) -> None:
        real_open(state, found, *args)
        opened.append(stream.running(state, found.key))

    if before == "queued":
        await crew.running(slot)
        go = crew.engine.go.set
    else:
        monkeypatch.setattr(send, "OPEN_WAIT_SECS", 0)
        held = asyncio.Event()
        made = crew.state.sessions.get_or_create.return_value

        async def _slow_start(*_args: Any, **_kwargs: Any) -> Any:
            await held.wait()
            return made

        crew.state.sessions.get_or_create = _slow_start
        go = held.set

    async def _stored(target: Any, message_id: str) -> bool:
        calls.append(message_id)
        if len(calls) == 2:
            go()
            await async_wait_until(lambda: any(message_id in t.message_ids for t in opened))
        return await real_stored(target, message_id)

    monkeypatch.setattr(stream, "open_turn", _open)
    monkeypatch.setattr(send, "_stored", _stored)
    try:
        sent = await crew.post(chat, headers=KEY)
    finally:
        go()
    assert len(calls) == 2
    named = [t for t in opened if sent["id"] in t.message_ids]
    assert len(named) == 1
    assert (sent["status"], sent["response_id"]) == ("started", named[0].response_id)
    assert await crew.post(chat, headers=KEY) == sent
    await crew.settle(slot)
