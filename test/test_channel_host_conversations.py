"""A bot's conversation list (``bots.<bot>.allow_conversations``).

The list says which conversations of a chat app a bot takes events from: empty is
every conversation, and a direct message always passes. The Bots page reads and
writes it, and the gateway's delivery and Stop gates ask it per event. Every
gateway call and policy gate is a stand-in. Spec: channel-host.md.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import bot_channels
from kiro_crew.channel_host import boot, deliver, host, settings, shim
from kiro_crew.config.loader_config import KiroCrewConfig

SESSION = "dashboard:chat-1-momo"
LISTED = "C0LISTED"
PRIVATE = "G0PRIVATE"


def _server(conversations: Any, *, bot: str = "momo", session: str = SESSION) -> dict[str, Any]:
    grant: dict[str, Any] = {"session": session, "allow_senders": ["U1"]}
    if conversations is not None:
        grant["allow_conversations"] = conversations
    return {
        "command": [sys.executable, "-m", "kirocrew_channel_slack"],
        "env": {},
        "account": bot,
        "channel_type": "slack",
        "bots": {bot: grant},
    }


def _event(conversation: str, *, kind: str = "message", thread: str = "") -> dict[str, Any]:
    return {
        "eventId": f"slack:momo:{conversation}:{kind}:{thread}",
        "name": "message.received",
        "cursor": "1",
        "data": {
            "channel_type": "slack",
            "conversation_id": conversation,
            "thread_id": thread,
            "message_id": "m1",
            "user_id": "U1",
            "kind": kind,
            "text": "hello",
        },
    }


class TestListensIn:
    def test_no_list_and_an_empty_list_are_every_conversation(self) -> None:
        for raw in (_server(None), _server([])):
            spec = settings.parse_server("slack-momo", raw)
            assert spec is not None and spec.bots[0].allow_conversations == ()
            assert spec.bots[0].listens_in("C0ANY", "slack")
            assert spec.bots[0].listens_in("", "slack")

    @pytest.mark.parametrize(
        ("conversation", "channel_type", "heard"),
        [
            (LISTED, "slack", True),
            (PRIVATE, "slack", True),
            ("C0OTHER", "slack", False),
            ("G0OTHER", "slack", False),
            # A direct message is never cut: its id is not known ahead.
            ("D0DIRECT", "slack", True),
            # Only a chat app with a direct-message rule gets one.
            ("D0DIRECT", "chat", False),
            ("D0DIRECT", "", False),
            # An event that names no conversation is not on any list.
            ("", "slack", False),
            # A listed id is matched whole, never as a prefix.
            (LISTED + "X", "slack", False),
        ],
    )
    def test_a_list_is_asked_per_conversation(
        self, conversation: str, channel_type: str, heard: bool
    ) -> None:
        spec = settings.parse_server("slack-momo", _server([LISTED, PRIVATE]))
        assert spec is not None
        assert spec.bots[0].listens_in(conversation, channel_type) is heard

    @pytest.mark.parametrize(
        ("conversation", "channel_type", "everyone"),
        [
            (LISTED, "slack", True),
            ("C0OTHER", "slack", False),
            # A listed one-to-one direct message: "*" never stands for its sender.
            ("D0DIRECT", "slack", False),
            # A chat app with no direct-message rule, or an entry naming none
            # (its type falls back to the server name): no channel counts.
            (LISTED, "slack-momo", False),
            ("D0DIRECT", "", False),
        ],
    )
    def test_the_wildcard_stands_only_for_a_listed_channel_that_is_no_direct_message(
        self, conversation: str, channel_type: str, everyone: bool
    ) -> None:
        spec = settings.parse_server("slack-momo", _server([LISTED, "D0DIRECT"]))
        assert spec is not None
        assert spec.bots[0].lists_channel(conversation, channel_type) is everyone

    def test_an_id_edited_by_hand_with_spaces_around_it_is_heard(self) -> None:
        spec = settings.parse_server("slack-momo", _server([f" {LISTED} ", f"{PRIVATE}\n"]))
        assert spec is not None and spec.bots[0].allow_conversations == (LISTED, PRIVATE)
        assert spec.bots[0].listens_in(LISTED, "slack")
        assert not spec.bots[0].listens_in("C0OTHER", "slack")

    @pytest.mark.parametrize(
        "bad",
        [LISTED, [1], [""], [LISTED, " "], ["C" * 201], {"C1": True}, ["C1"] * 501],
        ids=[
            "a-string",
            "a-number",
            "an-empty-id",
            "a-blank-id",
            "a-long-id",
            "an-object",
            "too-many",
        ],
    )
    def test_a_list_the_host_cannot_read_skips_the_bot(self, bad: Any) -> None:
        # Never read as empty: an empty list is every conversation.
        spec = settings.parse_server("slack-momo", _server(bad))
        assert spec is not None and spec.bots == ()


def _request(**over: Any) -> dict[str, Any]:
    body = {
        "tokens": {"bot_token": "xoxb-test-bot", "app_token": "xapp-test-app"},
        "allow_senders": ["W0177LYHHB9"],
    }
    body.update(over)
    return body


def _entry(current: Any = None, **over: Any) -> dict[str, Any]:
    parsed = bot_channels.parse_request("slack", _request(**over), creating=current is None)
    return bot_channels.build_entry(
        "slack", "momo", "momo", parsed, now=5.0, rev="r1", current=current, python=sys.executable
    )


class TestShimAfterADrop:
    @pytest.mark.asyncio
    async def test_a_stop_after_a_dropped_message_on_one_page_still_stops(
        self, tmp_path: Path
    ) -> None:
        # A message from an unlisted channel, then a Stop from a listed one, on one
        # poll page: the drop started no turn, so the Stop means the running one.
        seen: list[str] = []

        async def take(event: dict[str, Any]) -> bool | str:
            if event["data"]["kind"] == "stop":
                seen.append(event["eventId"])
                return True
            return host.DROPPED

        s = shim.EventsShim(
            "slack-momo",
            "momo",
            lambda: "http://127.0.0.1:1/mcp",
            "k",
            shim.CursorStore(tmp_path / "c.json"),
            take,
        )
        dropped, stop = _event("C0OTHER"), _event(LISTED, kind="stop")
        dropped["cursor"], stop["cursor"] = "41", "42"
        assert await s._take({"events": [dropped, stop], "cursor": "42"})
        assert seen == [stop["eventId"]] and s.cursor == "42"


class TestBotsPage:
    def test_the_entry_carries_the_list_and_the_host_reads_it(self) -> None:
        entry = _entry(allow_conversations=[f" {LISTED} ", PRIVATE, LISTED])
        assert entry["bots"]["momo"]["allow_conversations"] == [LISTED, PRIVATE]
        spec = settings.parse_server("slack-momo", entry)
        assert spec is not None and spec.bots[0].allow_conversations == (LISTED, PRIVATE)

    def test_an_empty_list_writes_the_entry_a_bot_without_the_field_has(self) -> None:
        assert _entry(allow_conversations=[]) == _entry()
        assert "allow_conversations" not in _entry()["bots"]["momo"]

    def test_an_edit_that_leaves_the_list_out_keeps_it_and_an_empty_one_clears_it(self) -> None:
        current = _entry(allow_conversations=[LISTED])
        kept = _entry(current, tokens={})
        assert kept["bots"]["momo"]["allow_conversations"] == [LISTED]
        cleared = _entry(current, tokens={}, allow_conversations=[])
        assert "allow_conversations" not in cleared["bots"]["momo"]

    @pytest.mark.parametrize(
        "edit", ["padded-name", "renamed-key", "second-grant", "different-bot", "bots-list"]
    )
    def test_a_save_without_a_list_refuses_a_grant_edited_by_hand(self, edit: str) -> None:
        current = _entry(allow_conversations=[LISTED])
        grant = current["bots"]["momo"]
        if edit == "padded-name":
            grant["bot"] = " momo "
        elif edit == "renamed-key":
            current["bots"] = {"worker": grant}
        elif edit == "second-grant":
            current["bots"]["other"] = {"bot": "momo", "allow_senders": ["W0177LYHHB9"]}
        elif edit == "different-bot":
            grant["bot"] = "nana"
        else:
            current["bots"] = [grant]
        with pytest.raises(bot_channels.ChannelRequestError) as refused:
            _entry(current, tokens={})
        assert refused.value.code == "invalid_entry"

    def test_a_sent_list_replaces_one_under_a_key_edited_by_hand(self) -> None:
        current = _entry(allow_conversations=[LISTED])
        current["bots"] = {"worker": current["bots"]["momo"]}
        replaced = _entry(current, tokens={}, allow_conversations=[PRIVATE])
        assert replaced["bots"] == {
            "momo": {
                "bot": "momo",
                "allow_senders": ["W0177LYHHB9"],
                "allow_conversations": [PRIVATE],
            }
        }

    @pytest.mark.parametrize("stored", [[1], [" "], "", "C0LISTED", {}, None], ids=repr)
    def test_a_kept_list_the_host_cannot_read_refuses_the_save(self, stored: Any) -> None:
        # Never dropped as if it were empty: the Bot would then hear every conversation.
        current = _entry()
        current["bots"]["momo"]["allow_conversations"] = stored
        with pytest.raises(bot_channels.ChannelRequestError) as refused:
            _entry(current, tokens={})
        assert refused.value.code == "invalid_entry"

    @pytest.mark.parametrize(
        ("value", "code"),
        [
            (LISTED, "invalid_allow_conversations"),
            # A null is not "left out": only a missing key keeps the stored list.
            (None, "invalid_allow_conversations"),
            (["general"], "invalid_allow_conversations"),
            (["#general"], "invalid_allow_conversations"),
            ([7], "invalid_allow_conversations"),
            ([f"C{n:04d}" for n in range(501)], "too_many_allow_conversations"),
        ],
        ids=["a-string", "a-null", "a-name", "a-hash-name", "a-number", "too-many"],
    )
    def test_a_bad_list_is_refused_by_field(self, value: Any, code: str) -> None:
        with pytest.raises(bot_channels.ChannelRequestError) as refused:
            bot_channels.parse_request("slack", _request(allow_conversations=value), creating=True)
        assert refused.value.code == code

    def test_the_distinct_id_cap_refuses_before_reading_the_rest(self) -> None:
        ids = [f"C{n:04d}" for n in range(501)]
        with pytest.raises(bot_channels.ChannelRequestError) as refused:
            bot_channels.parse_request(
                "slack", _request(allow_conversations=ids + ["general"]), creating=True
            )
        assert refused.value.code == "too_many_allow_conversations"

        accepted = bot_channels.parse_request(
            "slack",
            _request(allow_conversations=ids[:500] + ids[:10]),
            creating=True,
        )
        assert accepted["allow_conversations"] == ids[:500]
        assert len(accepted["allow_conversations"]) == 500

    def test_the_read_returns_the_list(self, tmp_path: Path) -> None:
        servers = {"slack-momo": _entry(allow_conversations=[LISTED])}
        (row,) = bot_channels.connections_for(servers, "momo", "momo", tmp_path, {})
        assert row["allow_conversations"] == [LISTED] and row["valid"] is True
        (row,) = bot_channels.connections_for(
            {"slack-momo": _entry()}, "momo", "momo", tmp_path, {}
        )
        assert row["allow_conversations"] == []

    @pytest.mark.parametrize(
        "stored",
        [[f"C{n:04d}" for n in range(501)], ["C" * 201], "C0LISTED"],
        ids=["too-many", "a-long-id", "a-string"],
    )
    def test_the_read_returns_no_list_the_host_rejects(self, stored: Any, tmp_path: Path) -> None:
        # A list past the host's bounds is never copied into the answer.
        entry = _entry()
        entry["bots"]["momo"]["allow_conversations"] = stored
        (row,) = bot_channels.connections_for({"slack-momo": entry}, "momo", "momo", tmp_path, {})
        assert row["valid"] is False and row["allow_conversations"] == []


@asynccontextmanager
async def _running(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, servers: dict[str, Any]
) -> AsyncIterator[SimpleNamespace]:
    """The gateway's delivery and Stop gates for *servers*, with a host that only parks."""
    captured: dict[str, Any] = {}
    release = asyncio.Event()

    class FakeHost:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            captured["args"], captured["kwargs"] = args, kwargs

        async def run(self) -> None:
            await release.wait()

    delivered: list[tuple[str, str]] = []
    stopped: list[str] = []

    async def deliver_to_session(
        get_state: Any, session_key: str, text: str, *args: Any, **kwargs: Any
    ) -> bool:
        delivered.append((session_key, text))
        return True

    async def stop_session(get_state: Any, session_key: str) -> None:
        stopped.append(session_key)

    monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", FakeHost)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    monkeypatch.setattr(
        "kiro_crew.mcp_gateway.secret_uri.resolve_secret_uris",
        lambda env, home, subject: (env, []),
    )
    monkeypatch.setattr(
        "kiro_crew.channel_host.posture_gate.conversation_permitted",
        lambda member, conversation: True,
    )
    monkeypatch.setattr(deliver, "deliver_to_session", deliver_to_session)
    monkeypatch.setattr(deliver, "stop_session", stop_session)
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {boot.PREVIEW_NAME: True, "mcp_events": True}
    cfg.channel_servers.servers = servers
    orch = SimpleNamespace(_cfg=cfg, _channel_host_task=None, dashboard_state=None)
    await boot.start_channel_host(orch, lambda member: True)
    try:
        yield SimpleNamespace(
            deliver=captured["args"][2],
            stop=captured["args"][6],
            may_stop=captured["kwargs"]["may_stop"],
            delivered=delivered,
            stopped=stopped,
        )
    finally:
        release.set()
        await asyncio.wait_for(orch._channel_host_task, 30)


class TestGates:
    @pytest.mark.asyncio
    async def test_message_from_unlisted_channel_starts_no_turn(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        servers = {"slack-momo": _server([LISTED, PRIVATE])}
        async with _running(monkeypatch, tmp_path, servers) as gates:
            taken = await gates.deliver("slack-momo", "momo", SESSION, _event("C0OTHER"))
            # Taken off the queue, so it is not tried again, and never delivered.
            assert taken is host.DROPPED and gates.delivered == []
            assert await gates.deliver("slack-momo", "momo", SESSION, _event(LISTED)) is True
            assert [key for key, _ in gates.delivered] == [SESSION]

    @pytest.mark.parametrize(
        ("conversation", "kind", "thread", "delivered"),
        [
            (LISTED, "message", "1700000000.000100", True),
            ("C0OTHER", "message", "1700000000.000100", False),
            (PRIVATE, "message", "", True),
            ("G0OTHER", "message", "", False),
            ("D0DIRECT", "message", "", True),
            ("C0OTHER", "reaction", "", False),
            ("C0OTHER", "interactive", "", False),
            ("C0OTHER", "title", "", False),
            ("", "message", "", False),
        ],
        ids=[
            "thread-reply-in-a-listed-channel",
            "thread-reply-in-an-unlisted-channel",
            "listed-private-channel",
            "unlisted-private-channel",
            "direct-message",
            "reaction-in-an-unlisted-channel",
            "button-in-an-unlisted-channel",
            "rename-in-an-unlisted-channel",
            "no-conversation-id",
        ],
    )
    @pytest.mark.asyncio
    async def test_each_event_follows_its_conversation(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        conversation: str,
        kind: str,
        thread: str,
        delivered: bool,
    ) -> None:
        servers = {"slack-momo": _server([LISTED, PRIVATE])}
        async with _running(monkeypatch, tmp_path, servers) as gates:
            event = _event(conversation, kind=kind, thread=thread)
            taken = await gates.deliver("slack-momo", "momo", SESSION, event)
            assert taken is (True if delivered else host.DROPPED)
            assert len(gates.delivered) == (1 if delivered else 0)

    @pytest.mark.asyncio
    async def test_a_stop_from_an_unlisted_channel_stops_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        servers = {"slack-momo": _server([LISTED])}
        async with _running(monkeypatch, tmp_path, servers) as gates:
            await gates.stop("slack-momo", "momo", SESSION, "C0OTHER")
            await gates.stop("slack-momo", "momo", SESSION, "")
            assert gates.stopped == []
            await gates.stop("slack-momo", "momo", SESSION, LISTED)
            await gates.stop("slack-momo", "momo", SESSION, "D0DIRECT")
            assert gates.stopped == [SESSION, SESSION]
            # The same answer for one that would take a waiting message off the queue.
            asked = ("C0OTHER", "", LISTED, "D0DIRECT")
            may = [await gates.may_stop("slack-momo", "momo", c) for c in asked]
            assert may == [False, False, True, True]

    @pytest.mark.asyncio
    async def test_a_stop_cannot_borrow_another_bots_channel_permission(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        server = _server(["C0AAA"], bot="a")
        server["bots"].update(_server(["C0BBB"], bot="b")["bots"])
        async with _running(monkeypatch, tmp_path, {"slack": server}) as gates:
            await gates.stop("slack", "a", SESSION, "C0BBB")
            assert gates.stopped == []
            await gates.stop("slack", "a", SESSION, "C0AAA")
            assert gates.stopped == [SESSION]

    @pytest.mark.asyncio
    async def test_an_empty_list_takes_every_channel_and_its_stop(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for conversations in (None, []):
            servers = {"slack-momo": _server(conversations)}
            async with _running(monkeypatch, tmp_path, servers) as gates:
                for conversation in ("C0ANY", "G0ANY", "D0DIRECT"):
                    event = _event(conversation)
                    assert await gates.deliver("slack-momo", "momo", SESSION, event) is True
                await gates.stop("slack-momo", "momo", SESSION, "C0ANY")
                assert len(gates.delivered) == 3 and gates.stopped == [SESSION]

    @pytest.mark.asyncio
    async def test_two_bots_each_take_their_own_channel(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        servers = {
            "slack-momo": _server(["C0MOMO"]),
            "slack-nana": _server(["C0NANA"], bot="nana", session="dashboard:chat-1-nana"),
        }
        async with _running(monkeypatch, tmp_path, servers) as gates:
            for server, bot, session in (
                ("slack-momo", "momo", SESSION),
                ("slack-nana", "nana", "dashboard:chat-1-nana"),
            ):
                for conversation in ("C0MOMO", "C0NANA"):
                    await gates.deliver(server, bot, session, _event(conversation))
                    await gates.stop(server, bot, session, conversation)
            assert [(key, "C0MOMO" in text) for key, text in gates.delivered] == [
                (SESSION, True),
                ("dashboard:chat-1-nana", False),
            ]
            assert gates.stopped == [SESSION, "dashboard:chat-1-nana"]
