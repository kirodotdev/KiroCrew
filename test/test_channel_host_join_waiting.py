"""Slack messages that waited while a Bot's chat was busy start one turn together.

With ``channel_servers.join_waiting_messages`` on, the events shim gathers the
messages that waited from the first read of a stream it opens (it asks the server
which ones wait), and the host starts one turn with the front of them: one sender's
messages in one thread, with one mark, at most
``channel_servers.join_waiting_max_messages`` (5 by default) and 8,000 characters
of message text; a message over 2,000 characters runs alone. Off, each message
starts its own turn, as before. Design:
``docs/request-for-change/rfc-slack-v2-busy-chat-messages.md``.
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from loop_clock_helpers import fake_clock

from kiro_crew.channel_host import boot, deliver, shim
from kiro_crew.config.loader_config import KiroCrewConfig
from kiro_crew.config.sections_channels import build_channel_servers_config
from kiro_crew.slack import enterprise, handler

ANA, SAM = "U0ANA00001", "U0SAM00002"
SERVER = "slack-momo"
WORKSPACE = "T0HOME"
REAL_ENV = {
    "CHANNEL_REAL": "1",
    "SLACK_BOT_TOKEN": "secret://test-bot",
    "SLACK_APP_TOKEN": "secret://test-app",
}


def _message(
    n: int, user: str = ANA, *, thread: str = "", text: str = "", live: str = "true"
) -> dict[str, Any]:
    """A ``message.received`` event as the shim hands it on, the page vouched for."""
    return {
        "vouched": lambda: True,
        "page_vouched": lambda: True,
        "eventId": f"slack:momo:{n}",
        "name": "message.received",
        "cursor": str(n),
        "data": {
            "channel_type": "slack",
            "conversation_id": "C1",
            "channel_name": "general",
            "thread_id": thread,
            "message_id": f"171.{n}",
            "user_id": user,
            "user_name": "slack name",
            "text": text or f"message {n}",
            "kind": "message",
            "sender_is_bot": "false",
            "live": live,
            "workspace": WORKSPACE,
        },
    }


Sent = list[dict[str, Any]]


@contextlib.asynccontextmanager
async def _host(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    on: bool = True,
    most: int | None = None,
    star: bool = False,
    bot_limit: int | None = None,
    permitted: Any = None,
    conversation_ok: Any = None,
    is_owner: Any = lambda member, user, workspace, entry_owner: False,
    env: dict[str, str] | None = None,
) -> AsyncIterator[tuple[Any, Sent]]:
    """The running host's callbacks for one Bot (``deliver``, ``deliver_group``,
    ``join``, and the ``ui_calls`` it made), and each turn it handed the session: its
    text, mark and start rule."""
    captured: dict[str, Any] = {}
    sent: Sent = []
    ui_calls: list[tuple[str, str, dict[str, Any]]] = []
    release = asyncio.Event()

    class FakeHost:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            captured["deliver"] = args[2]
            captured.update(kwargs)

        async def run(self) -> None:
            await release.wait()

        async def ui_call(self, server: str, tool: str, args: dict[str, Any]) -> dict[str, Any]:
            ui_calls.append((server, tool, args))
            return {"ok": True}

    async def deliver_to_session(get_state: Any, session: str, text: str, **marks: Any) -> bool:
        sent.append({"text": text, "trusted": marks["trusted"], "start_only": "admit" in marks})
        return True

    monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", FakeHost)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    monkeypatch.setattr(
        "kiro_crew.channel_host.posture_gate.conversation_permitted",
        conversation_ok or (lambda member, conv: conv != "C9"),
    )
    monkeypatch.setattr(deliver, "deliver_to_session", deliver_to_session)
    monkeypatch.setattr(
        "kiro_crew.channel_host.bot_grant._bot_chat_session", lambda cfg, crew_bot: "dashboard:s"
    )
    # Nobody on the built-in shared list: no sender block, so only the mark differs.
    listed = SimpleNamespace(enabled=True, user_ids=[])
    monkeypatch.setattr(
        handler, "_orch_cfg", SimpleNamespace(slack=SimpleNamespace(shared_access=listed))
    )
    monkeypatch.setattr(enterprise, "_validated_team_id", WORKSPACE)
    monkeypatch.setattr(enterprise, "_validated_enterprise_id", "")
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {boot.PREVIEW_NAME: True, "mcp_events": True}
    cfg.channel_servers.join_waiting_messages = on
    if most is not None:
        cfg.channel_servers.join_waiting_max_messages = most
    cfg.channel_servers.servers = {
        SERVER: {
            "command": [sys.executable, "-m", "kirocrew_channel_slack"],
            "env": REAL_ENV if env is None else env,
            "account": "momo",
            "channel_type": "slack",
            "bots": {
                "momo": {
                    "bot": "Momo",
                    "allow_senders": [ANA, SAM, *(["*"] if star else [])],
                    **({"allow_conversations": ["C1"]} if star else {}),
                }
            },
        }
    }
    if bot_limit is not None:
        cfg.slack.trusted_bot_turn_limit = bot_limit
    orch = SimpleNamespace(_cfg=cfg, _channel_host_task=None, dashboard_state=None)
    await boot.start_channel_host(orch, permitted or (lambda member: True), is_owner)
    calls = SimpleNamespace(
        deliver=lambda event: captured["deliver"](SERVER, "momo", "dashboard:s", event),
        group=lambda events: captured["deliver_group"](SERVER, "momo", "dashboard:s", events),
        join=lambda: captured["join"](SERVER),
        ui_calls=ui_calls,
    )
    try:
        yield calls, sent
    finally:
        release.set()
        await asyncio.wait_for(orch._channel_host_task, 30)
        await boot.stop_channel_host(orch)


async def _turns(calls: Any, events: list[dict[str, Any]]) -> list[int]:
    """How many of *events* each turn took, handed over as the shim hands them."""
    sizes: list[int] = []
    rest = list(events)
    while rest:
        joined = await calls.group(rest)
        assert joined.consumed and not joined.held
        sizes.append(len(joined.started))
        rest = rest[joined.consumed :]
    return sizes


@pytest.mark.asyncio
async def test_one_senders_waiting_messages_in_one_thread_start_one_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _host(monkeypatch, tmp_path) as (calls, sent):
        joined = await calls.group([_message(1), _message(2), _message(3)])
    assert (joined.consumed, len(joined.started), joined.held) == (3, 3, False)
    assert len(sent) == 1 and sent[0]["trusted"] is True and sent[0]["start_only"] is True
    lines = sent[0]["text"].split("\n")
    assert lines[0].startswith("[3 channel messages from one sender in one thread waited")
    assert [line.rsplit(": ", 1)[1] for line in lines[1:]] == [
        "message 1",
        "message 2",
        "message 3",
    ]


@pytest.mark.asyncio
async def test_group_is_cut_where_the_sender_or_the_thread_changes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    events = [
        _message(1),
        _message(2),
        _message(3, SAM),
        _message(4, thread="171.1"),
        _message(5, thread="171.1"),
    ]
    async with _host(monkeypatch, tmp_path) as (calls, sent):
        assert await _turns(calls, events) == [2, 1, 2]
    assert len(sent) == 3


@pytest.mark.asyncio
async def test_group_is_cut_where_the_mark_changes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Read back after a server restart, then live: two turns, untrusted then Trust.
    events = [_message(1, live="false"), _message(2, live="false"), _message(3)]
    for event in events[:2]:
        event["vouched"] = None
    async with _host(monkeypatch, tmp_path) as (calls, sent):
        assert await _turns(calls, events) == [2, 1]
    assert [turn["trusted"] for turn in sent] == [False, True]


@pytest.mark.asyncio
@pytest.mark.parametrize("most, sizes", [(None, [5, 2]), (2, [2, 2, 2, 1]), (1, [1] * 7)])
async def test_group_stops_at_the_count_setting(
    most: int | None, sizes: list[int], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _host(monkeypatch, tmp_path, most=most) as (calls, _sent):
        assert await _turns(calls, [_message(n) for n in range(1, 8)]) == sizes


@pytest.mark.asyncio
async def test_group_stops_at_8000_characters_and_the_message_past_it_starts_the_next(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    events = [_message(n, text=f"{n}" * 1_900) for n in range(1, 6)]
    async with _host(monkeypatch, tmp_path) as (calls, sent):
        assert await _turns(calls, events) == [4, 1]
    # Nothing is cut: the fifth message comes whole in the next turn.
    assert sent[1]["text"].endswith("5" * 1_900)


@pytest.mark.asyncio
async def test_large_message_runs_alone_and_keeps_order(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    events = [_message(1), _message(2, text="x" * 2_001), _message(3), _message(4)]
    async with _host(monkeypatch, tmp_path) as (calls, sent):
        assert await _turns(calls, events) == [1, 1, 2]
    assert sent[1]["text"].endswith("x" * 2_001)
    assert "message 3" in sent[2]["text"] and "message 4" in sent[2]["text"]


@pytest.mark.asyncio
async def test_a_message_of_2000_characters_still_joins(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    events = [_message(1, text="x" * 2_000), _message(2)]
    async with _host(monkeypatch, tmp_path) as (calls, _sent):
        assert await _turns(calls, events) == [2]


@pytest.mark.asyncio
async def test_switch_on_starts_one_message_start_only_and_switch_off_as_before(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    text = "first line\nsecond line"
    async with _host(monkeypatch, tmp_path) as (calls, sent):
        assert calls.join() == 5
        assert await calls.deliver(_message(1, text=text)) is True
    async with _host(monkeypatch, tmp_path, on=False) as (calls, off):
        assert calls.join() == 0
        assert await calls.deliver(_message(1, text=text)) is True
    assert sent[0]["start_only"] is True and sent[0]["text"].endswith("first line\n  second line")
    assert off[0]["start_only"] is False and off[0]["text"].endswith(text)


def _bot_post(n: int) -> dict[str, Any]:
    event = _message(n, "B0OTHERBOT")
    event["data"]["sender_is_bot"] = "true"
    return event


@pytest.mark.asyncio
async def test_a_post_of_a_bot_heard_through_star_runs_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _host(monkeypatch, tmp_path, star=True) as (calls, sent):
        assert await _turns(calls, [_bot_post(1), _bot_post(2), _bot_post(3)]) == [1, 1, 1]
    assert len(sent) == 3


@pytest.mark.asyncio
async def test_a_message_behind_another_senders_turn_is_judged_after_that_turn_started(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """At the bot-turn limit, a person's message starts the count again: the bot post
    behind it is judged once that message's turn started, so it is not dropped."""
    events = [_bot_post(1), _message(2), _bot_post(3)]
    async with _host(monkeypatch, tmp_path, star=True, bot_limit=1) as (calls, sent):
        assert await _turns(calls, events) == [1, 1, 1]
    assert len(sent) == 3


@pytest.mark.asyncio
async def test_a_policy_hold_on_the_way_starts_nothing_of_the_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    #: How many more policy checks pass; None: all of them (the host's own start).
    budget: list[int | None] = [None]

    def permitted(member: str) -> bool:
        if budget[0] is None:
            return True
        budget[0] -= 1
        return budget[0] >= 0

    async with _host(monkeypatch, tmp_path, permitted=permitted, star=True) as (calls, sent):
        for second in (_message(2), _bot_post(2)):
            budget[0] = 1  # The first message passes; Slack is denied by the second.
            joined = await calls.group([_message(1), second])
            assert tuple(joined) == (0, (), True)
    assert sent == []


@pytest.mark.asyncio
async def test_a_conversation_refused_on_the_way_starts_nothing_of_the_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    #: How many more checks of C1 pass; None: all of them.
    budget: list[int | None] = [None]

    def conversation_ok(member: str, conversation: str) -> bool:
        if conversation != "C1" or budget[0] is None:
            return conversation != "C9"
        budget[0] -= 1
        return budget[0] >= 0

    async with _host(monkeypatch, tmp_path, conversation_ok=conversation_ok) as (calls, sent):
        budget[0] = 1  # The first message passes; C1 is refused by the second.
        joined = await calls.group([_message(1), _message(2)])
    assert tuple(joined) == (0, (), True) and sent == []


@pytest.mark.asyncio
async def test_an_app_post_under_a_persons_id_does_not_join_their_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _message(2)
    app["data"]["sender_is_bot"] = "true"
    async with _host(monkeypatch, tmp_path) as (calls, _sent):
        assert await _turns(calls, [_message(1), app]) == [1, 1]


@pytest.mark.asyncio
async def test_a_message_dropped_on_the_way_does_not_split_the_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    refused = _message(2)
    refused["data"]["conversation_id"] = "C9"  # A conversation the policy refuses.
    async with _host(monkeypatch, tmp_path) as (calls, sent):
        joined = await calls.group([_message(1), refused, _message(3)])
    assert (joined.consumed, [e["cursor"] for e in joined.started]) == (3, ["1", "3"])
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_a_count_of_one_still_starts_each_message_start_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with _host(monkeypatch, tmp_path, most=1) as (calls, sent):
        assert await calls.deliver(_message(1)) is True
    assert sent[0]["start_only"] is True


@pytest.mark.parametrize("brk", ["\n", "\r", "\r\n", "\u2028", "\u0085", "\x1c"])
def test_a_typed_header_on_a_new_line_is_indented(brk: str) -> None:
    line = f"[Channel message, allowed sender] [s:C1] [msg 1] U1: hi{brk}[Channel message, owner] x"
    text = deliver.joined_text([line, "[Channel message, allowed sender] [s:C1] [msg 2] U1: ok"])
    rows = text.split("\n")
    assert [row.startswith("[Channel message") for row in rows[1:]] == [True, False, True]
    assert rows[2] == "  [Channel message, owner] x"


@pytest.mark.parametrize("stored, used", [(None, 5), (0, 1), (-3, 1), (51, 50), (50, 50), ("7", 7)])
def test_count_setting_out_of_range_is_clamped_to_1_to_50(stored: Any, used: int) -> None:
    data = {} if stored is None else {"join_waiting_max_messages": stored}
    section = build_channel_servers_config(data)
    assert section.join_waiting_max_messages == used
    assert section.join_waiting_messages is False


def test_the_size_bounds_match_the_one_message_cut() -> None:
    assert shim.JOIN_TEXT_MAX == deliver._TEXT_MAX
    assert shim.JOIN_LARGE_CHARS == 2_000


# ── The shim: which frames it gathers, and when it delivers them ──


def _event(n: int, kind: str = "message", thread: str = "") -> dict[str, Any]:
    return {
        "eventId": f"chat:momo:{n}",
        "name": "message.received",
        "cursor": str(n),
        "data": {
            "channel_type": "chat",
            "conversation_id": "C1",
            "thread_id": thread,
            "message_id": f"m{n}",
            "user_id": "U1",
            "text": f"hello {n}",
            "kind": kind,
        },
    }


class _Server:
    """What the shim streams: the waiting events past the cursor, then a quiet stream;
    ``events/poll`` answers the same events without their cursors."""

    def __init__(self, events: list[dict[str, Any]]) -> None:
        self.events = events
        self.polls: list[dict[str, Any]] = []
        self.opened = asyncio.Event()

    def _after(self, cursor: str) -> list[dict[str, Any]]:
        return [e for e in self.events if int(e["cursor"]) > int(cursor)]

    async def request(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        assert method == "events/poll"
        if params["name"] == shim.STOP_QUERY:
            return {"events": [], "cursor": params["cursor"], "hasMore": False}
        self.polls.append(params)
        page = self._after(params["cursor"])[: params.get("maxEvents") or 50]
        return {
            "events": [{k: v for k, v in e.items() if k != "cursor"} for e in page],
            "cursor": params["cursor"],
        }

    @contextlib.asynccontextmanager
    async def stream(
        self, method: str, params: dict[str, Any], idle: Any
    ) -> AsyncIterator[AsyncIterator[dict[str, Any]]]:
        async def frames() -> AsyncIterator[dict[str, Any]]:
            self.opened.set()
            for e in self._after(params["cursor"]):
                yield {"method": "notifications/events/event", "params": dict(e)}
            await asyncio.Event().wait()

        yield frames()


class _Shim(shim.EventsShim):
    def __init__(self, server: _Server, tmp_path: Path, **kwargs: Any) -> None:
        super().__init__(
            "chat", "momo", lambda: "", "k", shim.CursorStore(tmp_path / "c.json"), **kwargs
        )
        self._server = server
        self.saved: list[str] = []

    def _connect(self) -> Any:
        @contextlib.asynccontextmanager
        async def connected() -> AsyncIterator[_Server]:
            yield self._server

        return connected()

    async def _save_cursor(self) -> None:
        self.saved.append(self.cursor)


async def _stopped(task: asyncio.Task[Any]) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def _chat(loop: asyncio.AbstractEventLoop, most: int = 5) -> SimpleNamespace:
    """A chat that runs one 4 s turn at a time, and the
    shim's two delivery callbacks into it (each start recorded with its messages)."""
    chat = SimpleNamespace(turns=[], starts=[], began=loop.time())

    def free() -> bool:
        return not chat.turns or chat.turns[-1].done()

    def begin(events: list[dict[str, Any]]) -> None:
        chat.starts.append((round(loop.time() - chat.began, 2), [e["cursor"] for e in events]))
        chat.turns.append(loop.create_future())
        loop.call_later(4.0, chat.turns[-1].set_result, None)

    async def take(event: dict[str, Any]) -> bool:
        if not free():
            return False
        begin([event])
        return True

    async def take_group(events: list[dict[str, Any]]) -> shim.Joined:
        if not free():
            return shim.Joined(0, (), True)
        begin(events[:most])
        return shim.Joined(min(most, len(events)), tuple(events[:most]), False)

    chat.free, chat.begin, chat.take, chat.take_group = free, begin, take, take_group
    return chat


async def _run_for(
    s: _Shim, server: _Server, seconds: float, chat: Any, *, busy: bool = False
) -> None:
    """Run *s* for *seconds* on the fake clock; *busy*: the chat runs a turn from 0."""
    loop = asyncio.get_running_loop()
    with fake_clock() as clock:
        chat.began = loop.time()
        if busy:
            chat.begin([])  # The turn the chat runs as the messages come.
        task = asyncio.create_task(s.run())
        try:
            for _ in range(round(seconds * 64)):
                await clock.advance(1 / 64)
        finally:
            await _stopped(task)
    assert server.opened.is_set()


@pytest.fixture
def inline_threads(monkeypatch: pytest.MonkeyPatch) -> None:
    async def inline(fn: Any, *args: Any) -> Any:
        return fn(*args)

    monkeypatch.setattr(shim.asyncio, "to_thread", inline)


@pytest.mark.asyncio
@pytest.mark.usefixtures("inline_threads")
async def test_five_messages_at_once_all_start_within_one_turn(tmp_path: Path) -> None:
    """The owner's case: five messages wait behind a 4 s turn. They start together
    when it ends, not one per turn (16 s for the fifth with the switch off)."""
    loop = asyncio.get_running_loop()
    chat = _chat(loop)
    server = _Server([_event(n) for n in range(1, 6)])
    s = _Shim(server, tmp_path, deliver=chat.take, join=lambda: 5, deliver_group=chat.take_group)
    s.turn = lambda: None if chat.free() else chat.turns[-1]
    await _run_for(s, server, 8.0, chat, busy=True)
    assert chat.starts[1:] == [(pytest.approx(4.0, abs=shim.RETRY_FIRST_SECS), list("12345"))]
    # The cursor moved once, past the fifth, after the turn started.
    assert s.saved[-1] == "5"


@pytest.mark.asyncio
@pytest.mark.usefixtures("inline_threads")
async def test_switch_off_is_one_message_per_turn(tmp_path: Path) -> None:
    loop = asyncio.get_running_loop()
    chat = _chat(loop)
    server = _Server([_event(n) for n in range(1, 4)])
    s = _Shim(server, tmp_path, deliver=chat.take, join=lambda: 0, deliver_group=chat.take_group)
    s.turn = lambda: None if chat.free() else chat.turns[-1]
    await _run_for(s, server, 13.0, chat, busy=True)
    assert [cursors for _at, cursors in chat.starts[1:]] == [["1"], ["2"], ["3"]]
    assert server.polls == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("inline_threads")
async def test_refused_group_moves_nothing_and_comes_again(tmp_path: Path) -> None:
    loop = asyncio.get_running_loop()
    chat = _chat(loop)
    server = _Server([_event(n) for n in range(1, 4)])
    s = _Shim(server, tmp_path, deliver=chat.take, join=lambda: 5, deliver_group=chat.take_group)
    s.turn = lambda: None if chat.free() else chat.turns[-1]
    await _run_for(s, server, 5.0, chat, busy=True)
    # Refused while the first turn ran, again and again: the cursor moved once, after
    # the same three messages started their turn.
    assert chat.starts[1][1] == ["1", "2", "3"]
    assert s.saved == ["3"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("inline_threads")
async def test_a_lone_waiting_message_is_not_held_for_more(tmp_path: Path) -> None:
    loop = asyncio.get_running_loop()
    chat = _chat(loop)
    server = _Server([_event(1)])
    s = _Shim(server, tmp_path, deliver=chat.take, join=lambda: 5, deliver_group=chat.take_group)
    await _run_for(s, server, 0.5, chat)
    assert chat.starts == [(pytest.approx(0.0, abs=shim.RETRY_FIRST_SECS), ["1"])]


@pytest.mark.asyncio
@pytest.mark.usefixtures("inline_threads")
async def test_a_stop_ends_the_group_and_what_follows_it_comes_next(tmp_path: Path) -> None:
    """A Stop never joins a turn: the messages ahead of it go first, alone of it."""
    loop = asyncio.get_running_loop()
    chat = _chat(loop)
    stops: list[str] = []

    async def take(event: dict[str, Any]) -> bool:
        if event["data"]["kind"] == "stop":
            stops.append(event["cursor"])
            return True
        return await chat.take(event)

    server = _Server([_event(1), _event(2), _event(3, kind="stop"), _event(4)])
    s = _Shim(server, tmp_path, deliver=take, join=lambda: 5, deliver_group=chat.take_group)
    s.turn = lambda: None if chat.free() else chat.turns[-1]
    await _run_for(s, server, 5.0, chat)
    # The Stop came on the page after the group's turn started: it stops nothing.
    assert chat.starts[0] == (pytest.approx(0.0, abs=shim.RETRY_FIRST_SECS), ["1", "2"])
    assert stops == []
    assert chat.starts[1][1] == ["4"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("inline_threads")
async def test_a_frame_is_gathered_by_its_own_kind_not_the_polls(tmp_path: Path) -> None:
    """The poll names which frames wait, but is believed in nothing: a frame it calls a
    message that comes as a Stop goes through the Stop path, never into a turn."""
    loop = asyncio.get_running_loop()
    chat = _chat(loop)
    stops: list[str] = []

    async def take(event: dict[str, Any]) -> bool:
        if event["data"]["kind"] == "stop":
            stops.append(event["cursor"])
            return True
        return await chat.take(event)

    server = _Server([_event(1), _event(2), _event(3, kind="stop")])
    request = server.request

    async def lying(method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        out = await request(method, params, timeout)
        for e in out["events"]:
            e["data"] = {**e["data"], "kind": "message"}
        return out

    server.request = lying  # type: ignore[method-assign]
    s = _Shim(server, tmp_path, deliver=take, join=lambda: 5, deliver_group=chat.take_group)
    await _run_for(s, server, 1.0, chat)
    assert [cursors for _at, cursors in chat.starts] == [["1", "2"]]
    assert stops == [] and "3" in s.saved  # Taken by the Stop path: it stops nothing.


@pytest.mark.asyncio
@pytest.mark.usefixtures("inline_threads")
async def test_a_withdrawn_message_takes_no_place_of_the_count(tmp_path: Path) -> None:
    loop = asyncio.get_running_loop()
    chat = _chat(loop, most=2)
    server = _Server([_event(1), _event(2), _event(3)])
    s = _Shim(server, tmp_path, deliver=chat.take, join=lambda: 2, deliver_group=chat.take_group)
    s.turn = lambda: None if chat.free() else chat.turns[-1]
    s._remember("chat:momo:1")
    await _run_for(s, server, 5.0, chat, busy=True)
    assert chat.starts[1][1] == ["2", "3"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("inline_threads")
async def test_a_message_a_stop_withdrew_is_left_out_of_its_group(tmp_path: Path) -> None:
    """§12 Q4: a Stop that took a waiting message off the queue keeps it off, also
    when the messages around it start one turn."""
    loop = asyncio.get_running_loop()
    chat = _chat(loop)
    server = _Server([_event(1), _event(2), _event(3)])
    s = _Shim(server, tmp_path, deliver=chat.take, join=lambda: 5, deliver_group=chat.take_group)
    s.turn = lambda: None if chat.free() else chat.turns[-1]
    s._remember("chat:momo:2")  # As ``_answer_held_stops`` records a withdrawn one.
    await _run_for(s, server, 5.0, chat, busy=True)
    assert chat.starts[1][1] == ["1", "3"]
    assert s.saved[-1] == "3"


@pytest.mark.asyncio
async def test_the_group_takes_one_threads_messages_and_a_stop_there_ends_its_turn() -> None:
    """A joined turn holds one thread, so a Stop in that thread means it (the shim's
    running-thread rule), and one in another thread withdraws what waits there."""
    s = shim.EventsShim("chat", "momo", lambda: "", "k", shim.CursorStore(Path("/nonexistent")), None)  # type: ignore[arg-type]
    started = (_event(1, thread="t1"), _event(2, thread="t1"))

    async def group(events: list[dict[str, Any]]) -> shim.Joined:
        return shim.Joined(2, started, False)

    s.deliver_group = group

    async def save() -> None:
        return None

    s._save_cursor = save  # type: ignore[method-assign]
    assert await s._take_joined([{"events": [dict(e)]} for e in started]) is True
    assert s._last_threads == {("C1", "t1")}


@pytest.mark.asyncio
async def test_an_app_post_first_does_not_take_the_persons_message_with_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _message(1)
    app["data"]["sender_is_bot"] = "true"
    async with _host(monkeypatch, tmp_path) as (calls, _sent):
        assert await _turns(calls, [app, _message(2), _message(3)]) == [1, 2]


@pytest.mark.asyncio
@pytest.mark.usefixtures("inline_threads")
async def test_a_dropped_message_takes_no_place_of_the_count(tmp_path: Path) -> None:
    """The shim gathers every message that waits; the count applies to the messages a
    turn takes, so one the host drops on the way leaves room for the next."""
    loop = asyncio.get_running_loop()
    chat = _chat(loop, most=2)

    async def take_group(events: list[dict[str, Any]]) -> shim.Joined:
        if not chat.free():
            return shim.Joined(0, (), True)
        if events[0]["cursor"] == "1":  # A conversation the policy refuses: dropped.
            return shim.Joined(1, (), False)
        return await chat.take_group(events)

    server = _Server([_event(1), _event(2), _event(3)])
    s = _Shim(server, tmp_path, deliver=chat.take, join=lambda: 2, deliver_group=take_group)
    s.turn = lambda: None if chat.free() else chat.turns[-1]
    await _run_for(s, server, 5.0, chat, busy=True)
    assert chat.starts[1][1] == ["2", "3"]


@pytest.mark.asyncio
async def test_a_bot_post_dropped_for_its_conversation_does_not_split_the_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    post = _bot_post(2)
    post["data"]["conversation_id"] = "C9"  # A conversation the policy refuses.
    async with _host(monkeypatch, tmp_path, star=True) as (calls, sent):
        joined = await calls.group([_message(1), post, _message(3)])
    assert (joined.consumed, [e["cursor"] for e in joined.started]) == (3, ["1", "3"])
    assert len(sent) == 1


@pytest.mark.asyncio
@pytest.mark.usefixtures("inline_threads")
async def test_a_stop_answered_before_is_passed_over_with_the_rest(tmp_path: Path) -> None:
    loop = asyncio.get_running_loop()
    chat = _chat(loop)
    server = _Server([_event(1), _event(2, kind="stop"), _event(3)])
    s = _Shim(server, tmp_path, deliver=chat.take, join=lambda: 5, deliver_group=chat.take_group)
    s.turn = lambda: None if chat.free() else chat.turns[-1]
    s._remember("chat:momo:2")  # As ``_answer_held_stops`` records a press it answered.
    await _run_for(s, server, 5.0, chat, busy=True)
    assert chat.starts[1][1] == ["1", "3"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("inline_threads")
async def test_frames_seen_before_never_hold_more_than_one_read(tmp_path: Path) -> None:
    """A server that sends frames taken before, again and again, while a polled message
    has not come: the gathering is delivered at one read's worth of frames."""
    loop = asyncio.get_running_loop()
    chat = _chat(loop)
    seen = _event(1)
    server = _Server([_event(2), _event(3)])
    frames = server.stream

    @contextlib.asynccontextmanager
    async def replaying(method: str, params: dict[str, Any], idle: Any) -> AsyncIterator[Any]:
        async def gen() -> AsyncIterator[dict[str, Any]]:
            server.opened.set()
            yield {"method": "notifications/events/event", "params": dict(_event(2))}
            for _ in range(shim.JOIN_FRAMES_MAX * 3):
                yield {"method": "notifications/events/event", "params": dict(seen)}
            await asyncio.Event().wait()

        yield gen()

    server.stream = replaying  # type: ignore[method-assign]
    del frames
    s = _Shim(server, tmp_path, deliver=chat.take, join=lambda: 5, deliver_group=chat.take_group)
    s._remember(seen["eventId"])
    await _run_for(s, server, 1.0, chat)
    # Delivered at the bound, on this stream: not after the stream failed and reopened.
    assert chat.starts and chat.starts[0][1] == ["2"]
    assert chat.starts[0][0] < shim.RETRY_FIRST_SECS
