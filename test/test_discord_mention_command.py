"""A command typed after the bot's own Discord mention runs as that command.

Discord sends a mention as ``<@id>`` (``<@!id>`` for a nickname) in the raw
``content``, and its composer puts it first when a person picks the bot from the
member list. ``<@bot> !stop`` means the stop; any other mention, or a mention
that is not the very first token, leaves the message as chat.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from discord_helpers import _dispatcher

import kiro_crew.discord.transport_dispatch as td_mod
from kiro_crew.discord.client import DiscordInbound
from kiro_crew.discord.transport import DiscordTransport
from kiro_crew.messaging import dispatch
from kiro_crew.messaging.transport import InboundMessage

_BOT = "777123456789012345"
_MENTIONS = [f"<@{_BOT}>", f"<@!{_BOT}>"]


def _msg(text: str) -> InboundMessage:
    return InboundMessage(channel_type="discord", user_id="u1", conversation_id="c1", text=text)


def _busy_dispatcher() -> tuple[Any, Any, Any]:
    d, cli, sess = _dispatcher({"u1"})
    cli.bot_user_id = _BOT
    sess._busy = True
    return d, cli, sess


class TestCommandAfterTheBotsMention:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("mention", _MENTIONS)
    async def test_stop_cancels_the_running_turn(self, mention: str) -> None:
        d, cli, sess = _busy_dispatcher()
        await d.handle_message(_msg(f"{mention} !stop"))
        assert sess._gp.cancelled == 1
        assert sess._gp.steered == []
        assert "Stopped" in cli.sent[-1][0]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mention", _MENTIONS)
    @pytest.mark.parametrize("command", ["!new", "/new"])
    async def test_new_starts_a_conversation(self, mention: str, command: str) -> None:
        d, cli, _ = _dispatcher({"u1"})
        cli.bot_user_id = _BOT
        before = d._session_key("u1")
        await d.handle_message(_msg(f"{mention} {command}"))
        assert d._session_key("u1") != before
        assert "New conversation" in cli.sent[-1][0]

    @pytest.mark.asyncio
    async def test_a_bare_stop_still_cancels(self) -> None:
        d, _, sess = _busy_dispatcher()
        await d.handle_message(_msg("!stop"))
        assert sess._gp.cancelled == 1


class TestMentionsThatStayChat:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "text",
        [
            "<@999> !stop",
            f"<@{_BOT}9> !stop",
            f"<@{_BOT}>",
            f"<@{_BOT}> please stop",
            f"hey <@{_BOT}> !stop",
        ],
        ids=[
            "another-users-mention",
            "longer-id",
            "mention-alone",
            "mention-then-prose",
            "mention-mid-text",
        ],
    )
    async def test_reaches_the_running_turn_unchanged(self, text: str) -> None:
        d, _, sess = _busy_dispatcher()
        await d.handle_message(_msg(text))
        assert sess._gp.cancelled == 0
        assert sess._gp.steered == [text]


class TestTheSameGatesAsABareCommand:
    @pytest.mark.asyncio
    async def test_a_sender_off_the_allow_list_is_refused(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        events: list[dict[str, Any]] = []
        monkeypatch.setattr(
            "kiro_crew.discord.transport.sel",
            lambda: SimpleNamespace(log_api_access=lambda **kwargs: events.append(kwargs)),
        )
        d, cli, sess = _busy_dispatcher()
        transport = DiscordTransport(
            cli,  # type: ignore[arg-type]
            allowed_user_ids=["u1"],
            dispatch=d.handle_message,
        )
        await transport.receive(
            DiscordInbound(channel_id="c1", user_id="u2", text=f"<@{_BOT}> !stop")
        )
        assert sess._gp.cancelled == 0
        assert cli.sent == []
        assert [event["outcome"] for event in events] == ["denied"]
        await transport.receive(
            DiscordInbound(channel_id="c1", user_id="u1", text=f"<@{_BOT}> !stop")
        )
        assert sess._gp.cancelled == 1

    @pytest.mark.asyncio
    async def test_a_governance_deny_treats_it_as_the_bare_stop(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _denied(_channel_type: str) -> bool:
            return False

        monkeypatch.setattr(dispatch, "channel_inbound_permitted", _denied)
        monkeypatch.setattr(td_mod, "channel_inbound_permitted", _denied)
        d, cli, sess = _busy_dispatcher()
        for text in (f"<@{_BOT}> hello", f"<@{_BOT}> !stop now"):
            await d.handle_message(_msg(text))
        assert cli.sent == [] and sess._gp.steered == [] and sess._gp.cancelled == 0
        await d.handle_message(_msg(f"<@{_BOT}> !stop"))
        assert sess._gp.cancelled == 1
