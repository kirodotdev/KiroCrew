"""An agent reply sent without a renderer reaches Telegram as formatted text.

The dashboard reply mirror, the cron and sub-agent completion leg and the
compaction notice share ``messaging.egress``. The agent's reply or result is
markdown, the text the Telegram renderer would have converted to HTML, and
Telegram's plain send shows ``**bold**``, a code fence and a table's pipes
literally. The proactive ``send_message`` tool's ``format="markdown"`` already
sends through ``TelegramTransport.send_markdown``; these legs do too for that text,
and so do the dashboard mirror link's catch-up of past answers and its disconnect note.
Host text on the same legs (a cron failure alert's traceback) keeps the plain send,
so ``__init__`` and ``2**10`` arrive as written.

The real mirror leg and the real egress pair run against the real
``TelegramTransport`` and ``TelegramClient``; only the Bot API is a loopback fake.
"""

from __future__ import annotations

import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_mirror_helpers import _make_mirror_app, _prep
from chat_test_helpers import _make_state
from telegram_wire_helpers import telegram_wire
from test_chat_mirror import _FakeDiscordClient
from test_cron_channel_delivery import (
    _cron_service_double,
    _discord_orch,
    _governance,
    _job,
    _run_result_leg,
    _transport,
)
from test_cron_channel_target import TOPIC, _telegram

from kiro_crew.dashboard.chat_compaction_notice import (
    deliver_channel_compaction_notice,
    deliver_channel_text,
)
from kiro_crew.dashboard.chat_mirror import api_chat_slot_mirror_pause
from kiro_crew.dashboard.chat_runner import _deliver_cross_surface_reply
from kiro_crew.discord.transport import DiscordTransport
from kiro_crew.messaging.egress import channel_egress_parts, send_channel_parts
from kiro_crew.messaging.link import ChannelLink
from kiro_crew.telegram.client import TELEGRAM_MAX_TEXT
from kiro_crew.telegram.transport import TelegramTransport

_RAW_MARKUP = re.compile(r"\*\*|```")

_REPLY = (
    "**Done.** The `retry` flag is on, see [the docs](https://docs.example/a_b_c).\n\n"
    "```bash\nls -la <dir>\n```"
)

_TABLE = "**Result**\n\n| name | value |\n|---|---|\n| a | 1 |\n| b | 2 |"


def _html_is_balanced(text: str) -> bool:
    stack: list[str] = []
    for m in re.finditer(r"<(/?)(\w+)[^>]*>", text):
        if m.group(1):
            if not stack or stack.pop() != m.group(2):
                return False
        else:
            stack.append(m.group(2))
    return not stack


async def _mirror(monkeypatch: pytest.MonkeyPatch, tmp_path, text: str) -> list:
    state = _make_state(tmp_path)
    state.sessions.get_mirror_link = MagicMock(
        return_value=ChannelLink("telegram", channel_id="123")
    )
    async with telegram_wire(monkeypatch) as wire:
        state.register_channel_transport(TelegramTransport(wire.client, allowed_user_ids=[123]))
        await _deliver_cross_surface_reply(state, "k", text)
        return list(wire.messages())


@pytest.mark.asyncio
async def test_mirrored_reply_is_sent_as_telegram_html(monkeypatch, tmp_path) -> None:
    sent = await _mirror(monkeypatch, tmp_path, _REPLY)

    assert [call.get("parse_mode") for call in sent] == ["HTML"]
    assert sent[0].get("text") == (
        "<b>Done.</b> The <code>retry</code> flag is on, see "
        '<a href="https://docs.example/a_b_c">the docs</a>.\n\n'
        "<pre>ls -la &lt;dir&gt;</pre>"
    )


@pytest.mark.asyncio
async def test_prose_around_a_mirrored_table_is_formatted(monkeypatch, tmp_path) -> None:
    sent = await _mirror(monkeypatch, tmp_path, _TABLE)

    shown = "\n".join(call.get("text") for call in sent)
    assert shown.startswith("<b>Result</b>")
    assert "**" not in shown
    assert _html_is_balanced(shown)


@pytest.mark.asyncio
async def test_a_long_mirrored_reply_keeps_every_part_formatted(monkeypatch, tmp_path) -> None:
    code = "\n".join(f"line {i:04d} = {i} < {i + 1}" for i in range(450))
    sent = await _mirror(monkeypatch, tmp_path, f"**Log**\n\n```text\n{code}\n```\n\n**End**")

    assert len(sent) >= 3
    for call in sent:
        text = call.get("text")
        assert call.get("parse_mode") == "HTML"
        assert not _RAW_MARKUP.search(text)
        assert _html_is_balanced(text)
        assert len(text) <= TELEGRAM_MAX_TEXT


@pytest.mark.asyncio
async def test_the_completion_leg_pair_sends_what_send_markdown_sends(monkeypatch) -> None:
    """The cron and sub-agent leg ends in this pair; so does the compaction notice."""
    async with telegram_wire(monkeypatch) as wire:
        transport = TelegramTransport(wire.client, allowed_user_ids=[123])
        parts = await channel_egress_parts(_REPLY, transport.capabilities)
        await send_channel_parts(transport, "123", parts, thread_id=None, markdown=True)
        await transport.send_markdown("123", _REPLY)
        via_egress, via_markdown = wire.messages()

    assert via_egress.get("text") == via_markdown.get("text")
    assert via_egress.get("parse_mode") == "HTML"


_TRACEBACK = (
    "Cron: nightly\n\nFailed:\n"
    '  File "/srv/app/requests/__init__.py", line 3, in __init__\n'
    "ValueError: 2**10 and 3**2 differ"
)


@pytest.mark.asyncio
async def test_host_text_on_the_pair_arrives_as_written(monkeypatch) -> None:
    """A failure alert is host text: the plain send, no markdown render of it."""
    async with telegram_wire(monkeypatch) as wire:
        transport = TelegramTransport(wire.client, allowed_user_ids=[123])
        parts = await channel_egress_parts(_TRACEBACK, transport.capabilities)
        await send_channel_parts(transport, "123", parts, thread_id=None)
        (sent,) = wire.messages()

    assert sent.get("parse_mode") is None
    assert sent.get("text") == _TRACEBACK


async def _notice(monkeypatch: pytest.MonkeyPatch, tmp_path, send) -> list:
    state = _make_state(tmp_path)
    state.sessions.get_origin_link = MagicMock(return_value=None)
    state.sessions.get_mirror_link = MagicMock(
        return_value=ChannelLink("telegram", channel_id="123")
    )
    async with telegram_wire(monkeypatch) as wire:
        state.register_channel_transport(TelegramTransport(wire.client, allowed_user_ids=[123]))
        await send(state, "telegram:kirocrew:direct:123")
        return list(wire.messages())


@pytest.mark.asyncio
async def test_the_compaction_notice_is_sent_as_markdown(monkeypatch, tmp_path) -> None:
    async def send(state, key):
        await deliver_channel_compaction_notice(state, key, 91.0, success=True)

    sent = await _notice(monkeypatch, tmp_path, send)

    assert [call.get("parse_mode") for call in sent] == ["HTML"]


@pytest.mark.asyncio
async def test_caller_text_on_the_notice_leg_is_sent_as_written(monkeypatch, tmp_path) -> None:
    """The memory-guard notice is host text through the same leg."""

    async def send(state, key):
        await deliver_channel_text(state, key, _TRACEBACK, tool_name="chat.memory_guard_notice")

    sent = await _notice(monkeypatch, tmp_path, send)

    assert [(call.get("parse_mode"), call.get("text")) for call in sent] == [(None, _TRACEBACK)]


def _split_sends() -> MagicMock:
    tr = _transport()
    tr.send_message = AsyncMock(return_value="mid-plain")
    tr.send_markdown = AsyncMock(return_value="mid-markdown")
    return tr


@pytest.mark.asyncio
async def test_a_cron_agent_result_is_sent_as_markdown() -> None:
    orch, tr = _discord_orch(transport=_split_sends())
    await _run_result_leg(orch, _job(), result="**3** new issues")

    tr.send_markdown.assert_awaited()
    tr.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_cron_post_sub_agent_response_is_sent_as_markdown() -> None:
    orch, tr = _discord_orch(transport=_split_sends())
    orch.cron_svc = _cron_service_double(_job())
    with _governance():
        assert await orch._deliver_cron_response("cron:j1", "**sub-agent** says hi")

    tr.send_markdown.assert_awaited()
    tr.send_message.assert_not_awaited()


def _pinned_telegram() -> MagicMock:
    tr = _telegram()
    tr.send_message = AsyncMock(return_value="mid-plain")
    tr.send_markdown = AsyncMock(return_value="mid-markdown")
    return tr


@pytest.mark.asyncio
async def test_a_pinned_cron_agent_result_is_sent_as_markdown() -> None:
    orch, _ = _discord_orch()
    telegram = _pinned_telegram()
    orch.dashboard_state.channel_transports = {"telegram": telegram}
    await _run_result_leg(orch, _job(channel_type="telegram", target_id=TOPIC), result="**3**")

    telegram.send_markdown.assert_awaited()
    telegram.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_pinned_cron_failure_alert_keeps_the_plain_send() -> None:
    orch, _ = _discord_orch()
    telegram = _pinned_telegram()
    orch.dashboard_state.channel_transports = {"telegram": telegram}
    orch.cron_svc = _cron_service_double(_job(channel_type="telegram", target_id=TOPIC))
    with _governance():
        delivered, _, _ = await orch._deliver_failure_alert(
            _job(channel_type="telegram", target_id=TOPIC),
            mrkdwn="*digest* failed",
            plain=_TRACEBACK,
            actor_key="cron:j1",
        )

    assert delivered is True
    telegram.send_markdown.assert_not_awaited()
    assert [call.args[1] for call in telegram.send_message.await_args_list] == [_TRACEBACK]


@pytest.mark.asyncio
async def test_a_cron_failure_alert_keeps_the_plain_send_byte_for_byte() -> None:
    """The failure alert's plain twin reaches the origin leg as written."""
    orch, tr = _discord_orch(transport=_split_sends())
    with _governance():
        delivered, _, _ = await orch._deliver_failure_alert(
            _job(), mrkdwn="*digest* failed", plain=_TRACEBACK, actor_key="cron:j1"
        )

    assert delivered is True
    tr.send_markdown.assert_not_awaited()
    assert [call.args[1] for call in tr.send_message.await_args_list] == [_TRACEBACK]


_ANSWER = "**Done.** run `make test` and see [the docs](https://docs.example/a_b)"
_PLAN = "## Plan\n\n- read the log\n- fix the test"


async def _link_then_pause(monkeypatch: pytest.MonkeyPatch, tmp_path, transport, target: str):
    """Link slot ``s1``, which holds two answered turns, then disconnect it."""
    monkeypatch.setattr(
        "kiro_crew.platform.governance_profiles.governance_permits",
        lambda *args, **kwargs: SimpleNamespace(permitted=True),
    )
    state = _prep(tmp_path, monkeypatch)
    state.sessions.set_mirror_paused = MagicMock(return_value=False)
    state.register_channel_transport(transport)
    slot = state.get_or_create_slot("s1")
    for question, answer in (("is it fixed", _ANSWER), ("what next", _PLAN)):
        slot.append("user", question)
        slot.append("assistant", answer)
    slot.drain()
    app = _make_mirror_app(state)
    app.router.add_post("/api/chat/slots/{name}/mirror-pause", api_chat_slot_mirror_pause)
    async with TestClient(TestServer(app)) as http:
        resp = await http.post(
            "/api/chat/slots/s1/mirror-link",
            json={"channel_type": transport.channel_type, "target_id": target},
        )
        assert resp.status == 200, await resp.text()
        resp = await http.post("/api/chat/slots/s1/mirror-pause", json={"paused": True})
        assert resp.status == 200, await resp.text()


@pytest.mark.asyncio
async def test_a_mirror_link_catch_up_and_its_disconnect_note_are_telegram_html(
    monkeypatch, tmp_path
) -> None:
    """Each answer starts a line under its label, so one that opens with a heading
    renders it; the ``You:`` lines keep the plain send."""
    async with telegram_wire(monkeypatch) as wire:
        transport = TelegramTransport(wire.client, allowed_user_ids=[123])
        await _link_then_pause(monkeypatch, tmp_path, transport, "user:123")
        sent = [(call.get("parse_mode"), call.get("text")) for call in wire.messages()]

    assert sent[1:] == [
        (None, "You: is it fixed"),
        (
            "HTML",
            "Kiro Crew:\n<b>Done.</b> run <code>make test</code> and see "
            '<a href="https://docs.example/a_b">the docs</a>',
        ),
        (None, "You: what next"),
        ("HTML", "Kiro Crew:\n<b>Plan</b>\n\n\u2022 read the log\n\u2022 fix the test"),
        (
            "HTML",
            "\U0001f50c <i>Disconnected \u2014 the conversation continues in the dashboard.</i>",
        ),
    ]


@pytest.mark.asyncio
async def test_a_discord_catch_up_and_its_disconnect_note_are_sent_as_written(
    monkeypatch, tmp_path
) -> None:
    """Discord's ``send_markdown`` is the base's plain send: the text is unchanged."""
    transport = DiscordTransport(_FakeDiscordClient(), allowed_user_ids=["42"])
    await _link_then_pause(monkeypatch, tmp_path, transport, "user:42")

    assert [text for _, text in transport.client.sent[1:]] == [
        "You: is it fixed",
        f"Kiro Crew: {_ANSWER}",
        "You: what next",
        f"Kiro Crew: {_PLAN}",
        "\U0001f50c _Disconnected \u2014 the conversation continues in the dashboard._",
    ]
