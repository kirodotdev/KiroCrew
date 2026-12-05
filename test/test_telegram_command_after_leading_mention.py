"""``@ThisBot /stop`` in a forum Topic runs the command, as it does on Webex and WeCom.

A Topic served in ``mention`` mode needs the bot's handle, so ``@ThisBot /stop`` is
the natural way to stop a reply there. ``parse_command`` only reads a message that
starts with ``/``, so without this step the leading mention makes it ordinary chat,
steered into the running turn as text while the turn keeps running. Webex strips the
bot's leading mention before its parse and WeCom reads one leading ``@name`` token
before its own.
"""

from __future__ import annotations

import asyncio

import pytest
from telegram_helpers import FakeClient, _dispatcher

from kiro_crew.messaging.transport import InboundMessage
from kiro_crew.telegram.client import TelegramClient
from kiro_crew.telegram.transport import TelegramInboundMessage, TelegramTransport
from kiro_crew.testing.wait import finished

_CHAT = -100999
_ROUTE = ("forum", f"{_CHAT}:4")


def _message(
    text: str,
    *,
    attachments: list | None = None,
    mentions: tuple[str, ...] = ("kirocrewbot",),
    leading_mention: str = "kirocrewbot",
    has_entities: bool = True,
) -> TelegramInboundMessage:
    # By default Telegram marked the typed leading @handle as a ``mention`` entity.
    return TelegramInboundMessage(
        channel_type="telegram",
        user_id="7",
        conversation_id=str(_CHAT),
        text=text,
        thread_id="4",
        chat_type="supergroup",
        message_id=5,
        has_entities=has_entities,
        mentions=mentions,
        leading_mention=leading_mention,
        attachments=attachments or [],
    )


def _topic(activation: str = "mention"):
    d, cli, sess = _dispatcher(
        {7}, allow_forum=True, allowed_forum_chat_ids=[_CHAT], forum_activation=activation
    )
    d.bot_username = "KiroCrewBot"
    sess._busy = True
    return d, cli, sess


def _send(d, message: TelegramInboundMessage) -> None:
    asyncio.run(finished(d.handle_message(message), "the dispatcher's handling of the message"))


@pytest.mark.parametrize("activation", ["mention", "always"])
def test_a_mention_then_stop_stops_the_running_turn(activation: str) -> None:
    d, cli, sess = _topic(activation)
    _send(d, _message("@KiroCrewBot /stop"))
    assert sess._gp.cancelled == 1
    assert cli.sent[-1][0] == "🛑 Stopped."


def test_a_mention_then_new_starts_a_new_conversation() -> None:
    d, _cli, _sess = _topic()
    before = d._conv.current_gen(_ROUTE)
    _send(d, _message("@kirocrewbot /new"))  # the handle's case does not matter
    assert d._conv.current_gen(_ROUTE) == before + 1


@pytest.mark.parametrize(
    "text",
    [
        "@KiroCrewBot please /stop",  # the command is not the first word
        "@KiroCrewBot /usr/bin/python is broken",  # a path is chat, not a command
        "@KiroCrewBot what does /stop do?",
    ],
    ids=["not-first", "path", "question"],
)
def test_other_mentions_are_not_commands(text: str) -> None:
    d, _cli, sess = _topic()
    _send(d, _message(text))
    assert sess._gp.cancelled == 0


def test_a_mention_then_a_bare_directive_gets_its_usage_reply() -> None:
    d, cli, sess = _topic()
    _send(d, _message("@KiroCrewBot /queue"))
    assert cli.sent[-1][0] == "Those take a message: /queue <msg> or /steer <msg>."
    assert sess._gp.cancelled == 0


def test_another_bots_mention_before_a_command_is_kept() -> None:
    d, _cli, sess = _topic("always")
    _send(
        d,
        _message("@SomeOtherBot /stop", mentions=("someotherbot",), leading_mention="someotherbot"),
    )
    assert sess._gp.cancelled == 0


def test_a_leading_handle_that_is_not_the_mention_entity_is_kept() -> None:
    # The leading handle sat in a code span and the real mention came later: the
    # bot is mentioned, but the token to drop is not that mention, so it stays chat.
    d, _cli, sess = _topic()
    _send(d, _message("@KiroCrewBot /stop is what @KiroCrewBot said", leading_mention=""))
    assert sess._gp.cancelled == 0


def test_a_message_without_entities_falls_back_to_the_handle_token() -> None:
    # No entity list at all (a hand-built envelope): the gate's own token fallback.
    d, _cli, sess = _topic("always")
    _send(d, _message("@KiroCrewBot /stop", mentions=(), leading_mention="", has_entities=False))
    assert sess._gp.cancelled == 1


@pytest.mark.parametrize(
    ("entities", "expected"),
    [
        ([{"type": "mention", "offset": 0, "length": 12}], "kirocrewbot"),
        (
            [
                {"type": "code", "offset": 0, "length": 18},
                {"type": "mention", "offset": 32, "length": 12},
            ],
            "",
        ),
    ],
    ids=["leading-mention", "code-span-then-mention"],
)
def test_the_message_carries_only_a_mention_at_the_start(entities: list, expected: str) -> None:
    # From the Bot API envelope through the transport to what the dispatcher reads.
    text = "@KiroCrewBot /stop is what said @KiroCrewBot"
    inbound = TelegramClient._build_inbound(
        {
            "text": text,
            "entities": entities,
            "chat": {"id": _CHAT, "type": "supergroup"},
            "from": {"id": 7},
            "message_thread_id": 4,
        }
    )
    dispatched: list[InboundMessage] = []

    async def _dispatch(m: InboundMessage) -> None:
        dispatched.append(m)

    transport = TelegramTransport(
        FakeClient(),  # type: ignore[arg-type]
        allowed_user_ids=[7],
        allow_forum=True,
        allowed_forum_chat_ids=[_CHAT],
        dispatch=_dispatch,
    )
    asyncio.run(finished(transport.receive(inbound), "the transport's receive of the envelope"))
    assert [
        (getattr(m, "leading_mention", None), getattr(m, "mentions", None)) for m in dispatched
    ] == [(expected, ("kirocrewbot",))]


def test_a_command_with_a_file_is_still_content() -> None:
    # As with a bare ``/new`` caption: a file makes it a turn, not a control command.
    d, _cli, sess = _topic()
    before = d._conv.current_gen(_ROUTE)
    _send(d, _message("@KiroCrewBot /new", attachments=[{"file_id": "f1", "file_name": "a.txt"}]))
    assert d._conv.current_gen(_ROUTE) == before
    assert sess._gp.cancelled == 0


def test_the_bare_command_is_unchanged() -> None:
    d, _cli, sess = _topic("always")
    _send(d, _message("/stop"))
    assert sess._gp.cancelled == 1
