"""``@ThisBot /stop`` in a forum Topic runs the command instead of chatting it.

A Topic served in ``mention`` mode needs the bot's handle, so ``@ThisBot /stop`` is
how a person stops a reply there. ``parse_command`` reads only a message that starts
with ``/``, so the dispatcher drops this bot's own leading handle first when what
follows is a command or a mid-turn directive. Everything else keeps its mention.
"""

from __future__ import annotations

import asyncio

import pytest
from telegram_helpers import _dispatcher

from kiro_crew.telegram.transport import TelegramInboundMessage
from kiro_crew.testing.wait import finished

_CHAT = -100999
_ROUTE = ("forum", f"{_CHAT}:4")


def _message(text: str, *, attachments: list | None = None) -> TelegramInboundMessage:
    handles = tuple(t[1:].lower() for t in text.split() if t.startswith("@"))
    return TelegramInboundMessage(
        channel_type="telegram",
        user_id="7",
        conversation_id=str(_CHAT),
        text=text,
        thread_id="4",
        chat_type="supergroup",
        message_id=5,
        has_entities=bool(handles),
        mentions=handles,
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
    asyncio.run(finished(d.handle_message(message), "the dispatcher handling the message"))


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


def test_a_mention_then_a_bare_directive_gets_its_usage_reply() -> None:
    d, cli, sess = _topic()
    _send(d, _message("@KiroCrewBot /queue"))
    assert cli.sent and cli.sent[-1][0] == "Those take a message: /queue <msg> or /steer <msg>."
    assert sess._gp.steered == []


@pytest.mark.parametrize(
    ("activation", "text"),
    [
        ("mention", "@KiroCrewBot please /stop"),
        ("always", "@SomeOtherBot /stop"),
        ("mention", "@KiroCrewBot /usr/bin/python is broken"),
        ("mention", "@KiroCrewBot what does /stop do?"),
    ],
    ids=["not-first", "other-bot", "path", "question"],
)
def test_any_other_message_stays_chat(activation: str, text: str) -> None:
    d, _cli, sess = _topic(activation)
    _send(d, _message(text))
    assert sess._gp.cancelled == 0
    assert len(sess._gp.steered) == 1 and text in sess._gp.steered[0]


def test_a_mention_then_a_command_with_a_file_is_still_content() -> None:
    # As with a bare ``/new`` caption: a file makes it a turn, not a control command.
    d, _cli, sess = _topic()
    before = d._conv.current_gen(_ROUTE)
    _send(d, _message("@KiroCrewBot /new", attachments=[{"file_id": "f1", "file_name": "a.txt"}]))
    assert d._conv.current_gen(_ROUTE) == before
    assert sess._gp.cancelled == 0


def test_the_bare_command_is_unchanged() -> None:
    d, cli, sess = _topic("always")
    _send(d, _message("/stop"))
    assert sess._gp.cancelled == 1
    assert cli.sent[-1][0] == "🛑 Stopped."
