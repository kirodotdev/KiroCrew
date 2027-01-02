"""A plain ``send_message(channel_type=...)`` into a byte-capped channel is cut at
the 4x-pessimistic character floor instead of the channel's real byte budget.

The own-conversation leg (``_deliver_to_channel``) slices a plain body with
``chunk_text`` at ``capabilities.max_message_chars``. For Webex (7,000-byte cap)
and WeCom (20,480-byte cap) that value is only ``bytes // 4``, the safe floor for
a caller that cannot count bytes, so an ordinary ASCII report of 1,751+
characters reaches a Webex conversation as several messages, cut mid-word and
mid-code-fence, though Webex takes it whole. The messaging spec says every Webex
leg, the proactive sends included, is chunked by the byte path of
``chunk_for_transport``; the sibling owner-DM and configured-target legs do that.

Counts delivered parts; no clock.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.handlers import messaging as mod
from kiro_crew.messaging.link import ChannelLink
from kiro_crew.webex.transport import WEBEX_CAPABILITIES
from kiro_crew.wecom.transport import WECOM_CAPABILITIES


class _Transport:
    def __init__(self, capabilities: Any) -> None:
        self.capabilities = capabilities
        self.sent: list[str] = []

    def may_send_to(self, conversation_id: str, thread_id=None, *, principal: str = "") -> bool:
        return True

    async def send_message(self, conversation_id: str, text: str, thread_id=None) -> str:
        self.sent.append(text)
        # Webex returns an id; WeCom returns "" by contract (returns_message_id=False).
        return "MSG" if self.capabilities.returns_message_id else ""


async def _send(caps: Any, channel: str, text: str) -> _Transport:
    transport = _Transport(caps)
    link = ChannelLink(channel_type=channel, channel_id="conv-1")
    state = MagicMock()
    state.sessions.get_origin_link.return_value = link
    with (
        patch("kiro_crew.sel.sel", return_value=MagicMock()),
        patch.object(chat_runner, "_resolve_channel_target", return_value=(link, transport)),
        patch.object(chat_runner, "_authorize_recipient", return_value=True),
    ):
        ok, code, detail = await mod._deliver_to_channel(
            state, f"{channel}:conv-1", text, channel_type=channel
        )
    assert (ok, code, detail) == (True, "", "")
    return transport


def _report(n_chars: int) -> str:
    line = "Nightly build finished: 412 tests passed, 0 failed, coverage steady.\n"
    return (line * (n_chars // len(line) + 1))[:n_chars].rstrip() + "\n"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("caps", "channel"),
    [(WEBEX_CAPABILITIES, "webex"), (WECOM_CAPABILITIES, "wecom")],
)
async def test_an_ascii_report_under_the_byte_cap_arrives_as_one_message(caps, channel):
    # Twice the char floor (bytes // 4): over the floor, half the byte cap.
    text = _report(caps.max_message_chars * 2)
    assert len(text) > caps.max_message_chars
    assert len(text.encode("utf-8")) < caps.max_message_bytes
    transport = await _send(caps, channel, text)
    assert len(transport.sent) == 1, [len(p) for p in transport.sent]


@pytest.mark.asyncio
async def test_a_code_block_is_not_cut_open_across_webex_messages():
    # Webex renders a plain send as markdown, so a cut inside a fence leaves the
    # tail of the code rendered as prose.
    code = "\n".join(f"    step_{i:03d} = run('stage {i}')" for i in range(80))
    text = f"Here is the script:\n\n```python\n{code}\n```\n"
    caps = WEBEX_CAPABILITIES
    assert caps.max_message_chars < len(text) < caps.max_message_bytes
    transport = await _send(WEBEX_CAPABILITIES, "webex", text)
    for part in transport.sent:
        assert part.count("```") % 2 == 0, part[:80]


@pytest.mark.asyncio
async def test_a_cjk_body_still_fits_the_webex_byte_cap():
    # Guard: whatever the split, no part may exceed the byte cap.
    unit = "构建完成，全部测试通过。"  # 3 bytes a character
    text = unit * (WEBEX_CAPABILITIES.max_message_bytes // len(unit.encode("utf-8")) + 50)
    transport = await _send(WEBEX_CAPABILITIES, "webex", text)
    assert len(transport.sent) >= 2
    assert all(
        len(p.encode("utf-8")) <= WEBEX_CAPABILITIES.max_message_bytes for p in transport.sent
    )
    assert "".join(transport.sent).replace("\n", "") == text


_CAPS = [(WEBEX_CAPABILITIES, "webex"), (WECOM_CAPABILITIES, "wecom")]


@pytest.mark.asyncio
@pytest.mark.parametrize(("caps", "channel"), _CAPS, ids=["webex", "wecom"])
@pytest.mark.parametrize("delta", [-1, 0, 1])
async def test_a_body_one_byte_either_side_of_the_cap(caps, channel, delta):
    """At or under the cap: one part, sent exactly as written. One over: two parts cut
    at a line break, each within the cap."""
    text = _report(caps.max_message_bytes + 200)[: caps.max_message_bytes + delta]
    transport = await _send(caps, channel, text)
    if delta <= 0:
        assert transport.sent == [text]
    else:
        assert len(transport.sent) == 2, [len(p) for p in transport.sent]
        assert all(len(p.encode("utf-8")) <= caps.max_message_bytes for p in transport.sent)
        assert transport.sent[0].endswith("coverage steady."), transport.sent[0][-40:]


@pytest.mark.asyncio
@pytest.mark.parametrize(("caps", "channel"), _CAPS, ids=["webex", "wecom"])
async def test_mixed_cjk_and_emoji_parts_fit_the_cap_and_keep_every_glyph(caps, channel):
    """CJK costs 3 bytes and emoji 4 (a ZWJ family more): parts are sized in bytes."""
    line = "构建完成 build \u2705 全部通过 \U0001f469\u200d\U0001f469\u200d\U0001f467 rocket \U0001f680 测试\n"
    text = line * (caps.max_message_bytes // len(line.encode("utf-8")) * 2)
    transport = await _send(caps, channel, text)
    assert len(transport.sent) >= 2
    assert all(len(p.encode("utf-8")) <= caps.max_message_bytes for p in transport.sent)
    assert "".join("".join(transport.sent).split()) == "".join(text.split())
    for part in transport.sent[:-1]:
        assert part.endswith("测试"), part[-20:]


@pytest.mark.asyncio
@pytest.mark.parametrize(("caps", "channel"), _CAPS, ids=["webex", "wecom"])
async def test_a_code_fence_opening_just_before_the_cap_is_closed_and_reopened(caps, channel):
    prose = _report(caps.max_message_bytes - 30)
    code = "\n".join(f"step_{i:03d} = run('stage {i}')" for i in range(20))
    text = f"{prose}\n```python\n{code}\n```\nDone."
    transport = await _send(caps, channel, text)
    assert len(transport.sent) >= 2
    for part in transport.sent:
        assert part.count("```") % 2 == 0, part[-80:]
        assert len(part.encode("utf-8")) <= caps.max_message_bytes
    assert transport.sent[-1].rstrip().endswith("Done.")


@pytest.mark.asyncio
async def test_a_url_across_the_webex_cap_arrives_whole():
    url = "https://github.com/kirodotdev/KiroCrew/actions/runs/123456789/job/987654321"
    cap = WEBEX_CAPABILITIES.max_message_bytes
    prose = ("The release build failed and the log is long. " * (cap // 40))[: cap - 40]
    text = prose + " Full log: " + url + " and more words follow."
    transport = await _send(WEBEX_CAPABILITIES, "webex", text)
    assert len(transport.sent) == 2
    assert any(url in p for p in transport.sent), [p[-60:] for p in transport.sent]


@pytest.mark.asyncio
async def test_a_plain_send_to_discord_keeps_each_code_fence_whole():
    # Discord renders a plain send as markdown and caps a message at 1900 chars, so
    # a fixed-width slice through a fence leaves a part with code rendered as prose.
    from kiro_crew.discord.transport import DISCORD_CAPABILITIES

    code = "\n".join(f"line {i:03d}" for i in range(400))
    text = f"Log:\n```\n{code}\n```\n"
    assert len(text) > DISCORD_CAPABILITIES.max_message_chars
    transport = await _send(DISCORD_CAPABILITIES, "discord", text)
    assert len(transport.sent) > 1
    for part in transport.sent:
        assert len(part) <= DISCORD_CAPABILITIES.max_message_chars
        assert part.count("```") % 2 == 0, part[:80]
