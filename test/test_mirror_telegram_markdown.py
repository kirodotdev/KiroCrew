"""An agent reply sent without a renderer reaches Telegram as formatted text.

The dashboard reply mirror, the cron and sub-agent completion leg and the
compaction notice share ``messaging.egress``. It carries the agent's own markdown,
the text the Telegram renderer would have converted to HTML, and Telegram's plain
send shows ``**bold**``, a code fence and a table's pipes literally. The proactive
``send_message`` tool's ``format="markdown"`` already sends through
``TelegramTransport.send_markdown``; these legs have to as well.

The real mirror leg and the real egress pair run against the real
``TelegramTransport`` and ``TelegramClient``; only the Bot API is a loopback fake.
"""

from __future__ import annotations

import re
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state
from telegram_wire_helpers import telegram_wire

from kiro_crew.dashboard.chat_runner import _deliver_cross_surface_reply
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
        await send_channel_parts(transport, "123", parts, thread_id=None)
        await transport.send_markdown("123", _REPLY)
        via_egress, via_markdown = wire.messages()

    assert via_egress.get("text") == via_markdown.get("text")
    assert via_egress.get("parse_mode") == "HTML"
