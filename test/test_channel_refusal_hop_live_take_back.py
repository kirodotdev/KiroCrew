"""A refusal hop takes the refused text back on channels that show a turn live.

On a V2 content-filter refusal kiro-cli streams the refused model's text, then a
``model_fallback`` hop (``cause: refused``), then the fallback's answer
(``test/fixtures/acp_frames/kiro/refusal-fallback-live.jsonl``). ``TurnDriver`` hands
the cut text to the renderer (``Renderer.on_refusal_hop``). A renderer whose open
message is edited in place (Discord, Telegram, WhatsApp, WeCom, Webex's status frame)
drops it from that message, so the next frame and the final message show the answer;
Slack's channel renderer holds the reply whole and drops it there. When nothing answers
and the turn ends ``refusal``, the refused text is the reply. ``kirocrew chat`` cannot
take printed text back: it says so on stderr, and ``--json`` hands over the answer alone.

Each case drives the real ``TurnDriver`` (or the real ``ChannelTurns``) into the real
renderer over its fake client, and reads what each message ends up saying.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from channel_turn_fakes import complete, text, tool_call
from channel_turns_helpers import governance_fixture  # noqa: F401
from channel_turns_helpers import published_fixture  # noqa: F401
from channel_turns_helpers import spooled_fixture  # noqa: F401
from discord_helpers import FakeClient as FakeDiscordClient
from telegram_helpers import FakeClient as FakeTelegramClient
from test_channel_compaction_replay_retracts_notices import _Webex, _WeCom, _WhatsApp
from test_channel_refusal_hop_takes_back_text import _run
from test_slack_renderer import _RecSlack
from test_whatsapp_turn_renderer import CAPS as WHATSAPP_CAPS
from test_whatsapp_turn_renderer import FakeClient as FakeWhatsAppClient
from test_whatsapp_turn_renderer import FakeTransport as FakeWhatsAppTransport

from kiro_crew import cli_chat
from kiro_crew.acp.engine_fallback import ModelFallbackNotice
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_MODEL_FALLBACK,
    EVENT_TEXT_CHUNK,
    STOP_REASON_REFUSAL,
    AcpEvent,
)
from kiro_crew.cli_chat_result import ChatResult
from kiro_crew.discord.renderer import DiscordRenderer
from kiro_crew.discord.transport import DISCORD_CAPABILITIES
from kiro_crew.messaging.driver import APPROVAL_AUTO, TurnDriver
from kiro_crew.messaging.renderer import REFUSAL_HOP, OutputEvent
from kiro_crew.slack.renderer import SlackRenderer
from kiro_crew.telegram.renderer import TelegramRenderer
from kiro_crew.telegram.transport import TELEGRAM_CAPABILITIES
from kiro_crew.testing.wait import await_until
from kiro_crew.whatsapp.turn_renderer import WhatsAppRenderer

_REFUSED = "That request was declined."
_ANSWER = "Here is the answer."


def _hop() -> AcpEvent:
    notice = ModelFallbackNotice("model-a", "model-b", "refused", promoted=False)  # type: ignore[arg-type]
    return AcpEvent(kind=EVENT_MODEL_FALLBACK, model_fallback=notice)


_RECOVERED = [text(_REFUSED), _hop(), text(_ANSWER), complete()]
_UNANSWERED = [text(_REFUSED), _hop(), complete(STOP_REASON_REFUSAL)]


class _Provider:
    def __init__(self, events: list[Any]) -> None:
        self._events = events

    async def stream(self, message: str, **kw: Any) -> Any:
        for event in self._events:
            yield event


def _messages(client: Any, mid_of: Any) -> list[str]:
    """Each message as it stands at the end: its send, then its edits."""
    shown = {mid_of(n): body for n, (body, *_rest) in enumerate(client.sent, start=101)}
    for mid, body, *_rest in client.edits:
        if mid in shown:
            shown[mid] = body
    return [body for mid, body in shown.items() if mid not in getattr(client, "deleted", [])]


def _discord() -> tuple[Any, Any]:
    client = FakeDiscordClient()
    renderer = DiscordRenderer(client, "chan", DISCORD_CAPABILITIES, session_key="sk")
    return renderer, lambda: _messages(client, str)


def _telegram() -> tuple[Any, Any]:
    client = FakeTelegramClient()
    renderer = TelegramRenderer(client, 42, TELEGRAM_CAPABILITIES, session_key="telegram:1")
    return renderer, lambda: _messages(client, int) + [md for md, *_ in client.rich_sent]


def _slack() -> tuple[Any, Any]:
    client = _RecSlack()
    renderer = SlackRenderer(client, "C1", "t1", reactions_enabled=False)

    def everything_sent() -> list[str]:
        return [str(v) for _name, kw in client.calls for v in kw.values() if v]

    return renderer, everything_sent


def _drive(renderer: Any, events: list[Any]) -> str:
    async def go() -> str:
        driver = TurnDriver(_Provider(events), renderer, approval_mode=APPROVAL_AUTO)
        try:
            return await driver.run("hi")
        finally:
            await renderer.close()

    return asyncio.run(go())


_DRIVEN = [
    pytest.param(_discord, id="discord"),
    pytest.param(_telegram, id="telegram"),
    pytest.param(_slack, id="slack"),
]


@pytest.mark.parametrize("make", _DRIVEN)
def test_a_live_message_ends_with_only_the_fallback_answer(make) -> None:
    renderer, shown = make()

    _drive(renderer, _RECOVERED)

    assert not any(_REFUSED in body for body in shown()), shown()
    assert any(_ANSWER in body for body in shown()), shown()


@pytest.mark.parametrize("make", _DRIVEN)
def test_a_refusal_nothing_answered_keeps_the_refused_text(make) -> None:
    renderer, shown = make()

    _drive(renderer, _UNANSWERED)

    assert any(_REFUSED in body for body in shown()), shown()


@pytest.mark.parametrize("make", _DRIVEN)
def test_text_before_the_last_tool_call_stays_on_a_live_message(make) -> None:
    renderer, shown = make()
    events = [text("Looking now."), tool_call(), text(_REFUSED), _hop(), text(_ANSWER), complete()]

    reply = _drive(renderer, events)

    assert reply == f"Looking now.\n\n{_ANSWER}"
    assert not any(_REFUSED in body for body in shown()), shown()
    assert any(_ANSWER in body for body in shown()), shown()


_SURFACES = [
    pytest.param(_WhatsApp, id="whatsapp"),
    pytest.param(_Webex, id="webex"),
    pytest.param(_WeCom, id="wecom"),
]


@pytest.mark.parametrize("make", _SURFACES)
def test_an_edited_bubble_ends_with_only_the_fallback_answer(make, tmp_path: Path) -> None:
    surface = make(tmp_path)

    _run(_RECOVERED, surface.renderer)

    assert surface.screen() == [_ANSWER]


@pytest.mark.parametrize("make", _SURFACES)
def test_an_edited_bubble_keeps_a_refusal_nothing_answered(make, tmp_path: Path) -> None:
    surface = make(tmp_path)

    _run(_UNANSWERED, surface.renderer)

    assert surface.screen() == [_REFUSED]


class _ChatProvider:
    def __init__(self, events: list[Any]) -> None:
        self._events = events

    def stream(self, message: str) -> Any:
        async def gen() -> Any:
            for event in self._events:
                yield event

        return gen()


def _chat(events: list[Any], result: ChatResult | None) -> None:
    asyncio.run(
        cli_chat._send_and_print(_ChatProvider(events), "hi", interactive=False, result=result)
    )


def test_kirocrew_chat_says_the_printed_text_was_refused(capsys) -> None:
    _chat(_RECOVERED, None)

    out, err = capsys.readouterr()
    assert out.endswith(_ANSWER + "\n"), out
    assert cli_chat.REFUSAL_HOP_NOTE in err
    assert _REFUSED not in err


def test_kirocrew_chat_says_when_the_refused_text_is_the_reply(capsys) -> None:
    _chat(_UNANSWERED, None)

    out, err = capsys.readouterr()
    assert out.strip() == _REFUSED
    assert err.index(cli_chat.REFUSAL_HOP_NOTE) < err.index(cli_chat.REFUSAL_KEPT_NOTE), err


def test_kirocrew_chat_json_hands_over_only_the_answer() -> None:
    result = ChatResult()

    _chat(_RECOVERED, result)

    assert "".join(result.parts) == _ANSWER


def test_kirocrew_chat_json_keeps_a_refusal_nothing_answered() -> None:
    result = ChatResult()

    _chat(_UNANSWERED, result)

    assert "".join(result.parts) == _REFUSED


def test_kirocrew_chat_without_a_hop_says_nothing(capsys) -> None:
    _chat([AcpEvent(kind=EVENT_TEXT_CHUNK, text=_ANSWER), AcpEvent(kind=EVENT_COMPLETE)], None)

    out, err = capsys.readouterr()
    assert out == _ANSWER + "\n"
    assert cli_chat.REFUSAL_HOP_NOTE not in err and cli_chat.REFUSAL_KEPT_NOTE not in err


class _HeldTransport(FakeWhatsAppTransport):
    """WhatsApp's transport whose first send waits until the test lets it land."""

    def __init__(self) -> None:
        super().__init__()
        self.release = asyncio.Event()
        self.sending = asyncio.Event()

    async def send_message(self, jid: str, content: str) -> str:
        if not self.sent:
            self.sending.set()
            await self.release.wait()
        return await super().send_message(jid, content)

    send_rendered = send_message


def test_a_whatsapp_hop_during_a_seal_in_flight_keeps_the_answer() -> None:
    refused = "Declined.\n" * 600  # settled lines past one message: the live flush seals one

    async def go() -> list[str]:
        transport = _HeldTransport()
        client = FakeWhatsAppClient()
        transport.client = client
        renderer = WhatsAppRenderer(transport, client, "chat@s.whatsapp.net", WHATSAPP_CAPS)
        renderer._last_edit_at = 0.0
        hop: asyncio.Future[None] | None = None
        try:
            await renderer.on_text_chunk(refused)
            await await_until(transport.sending, what="the first send")
            hop = asyncio.ensure_future(
                renderer.dispatch(OutputEvent(kind=REFUSAL_HOP, text=refused))
            )
            await asyncio.sleep(0)
            transport.release.set()
            await await_until(hop, what="the refusal hop")
            await renderer.on_text_chunk(_ANSWER)
            await await_until(
                asyncio.ensure_future(renderer.on_done("end_turn")), what="the turn's end"
            )
        finally:
            transport.release.set()
            if hop is not None and not hop.done():
                hop.cancel()
            await renderer.close()
        bubbles = {f"ID{n}": body for n, (_jid, body) in enumerate(transport.sent, start=1)}
        for message_id, body in client.edits:
            bubbles[message_id] = body
        return list(bubbles.values())

    assert any(_ANSWER in body for body in asyncio.run(go()))
