"""A turn that closes with no text reads as such on every bridge, not as a bare ``…``.

The driver states the empty-turn verdict once and hands it to the renderer on
``DONE`` (``Renderer.empty_turn_notice``), "to post where its bare placeholder
would otherwise go" (messaging spec, "The empty-turn verdict"), as Discord does.
Sealed with a bare ``…`` instead (or the error line only for a bare ``error``
stop), a model that returned nothing, a refusal, or a tool the watchdog judged
stuck would all read as a finished, empty reply. The real
``TurnDriver`` runs a scripted provider that streams no text (or, as the
control, an answer) into each bridge's real renderer; the screen is everything
the bridge's fake client was handed.
The three Chinese-language bridges post the same verdict in Chinese, while the
driver's sentence, the one the transcript records, stays English. A turn that
streams text and then closes on an ``error:`` terminal ends with the same
verdict after its text, so the start of an answer is not read as the reply.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from telegram_helpers import FakeClient as TelegramFake
from test_feishu_renderer import FakeClient as FeishuFake
from test_feishu_renderer import _renderer as feishu_renderer
from test_imessage_renderer import FakeClient as IMessageFake
from test_imessage_renderer import _renderer as imessage_renderer
from test_teams_renderer import _EditingClient as TeamsFake
from test_webex_renderer import FakeClient as WebexFake
from test_webex_renderer import _renderer as webex_renderer
from test_wecom_renderer import FakeClient as WeComFake
from test_wecom_renderer import _renderer as wecom_renderer
from test_weixin_dispatch import FakeClient as WeixinFake
from test_whatsapp_turn_renderer import make as whatsapp_make

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_STEER_CONSUMED,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    AcpEvent,
)
from kiro_crew.acp.types_stop import (
    STOP_REASON_CANCELLED,
    STOP_REASON_COMPACTION_FAILED,
    STOP_REASON_END_TURN,
    STOP_REASON_REFUSAL,
)
from kiro_crew.messaging import TurnDriver
from kiro_crew.messaging import commands as messaging_commands
from kiro_crew.messaging import driver as messaging_driver
from kiro_crew.messaging.commands import empty_turn_notice_zh
from kiro_crew.messaging.dispatch import _TransientCompactionRetryGuard
from kiro_crew.messaging.empty_turn_copy import (
    EMPTY_TURN_NOTICE,
    EMPTY_TURN_NOTICE_AFTER_WORK,
    EMPTY_TURN_NOTICE_ERROR,
    EMPTY_TURN_NOTICE_ERROR_AFTER_WORK,
    EMPTY_TURN_NOTICE_REFUSAL,
)
from kiro_crew.teams.renderer import TeamsRenderer
from kiro_crew.teams.transport import TEAMS_CAPABILITIES
from kiro_crew.telegram.renderer import TelegramRenderer
from kiro_crew.telegram.transport import TELEGRAM_CAPABILITIES
from kiro_crew.weixin.client import ContextTokenStore
from kiro_crew.weixin.transport import WEIXIN_CAPABILITIES
from kiro_crew.weixin.turn_renderer import WeixinRenderer


class _Provider:
    """A turn that streams *text* (none by default) and closes with
    *stop_reason*, after one tool call when *tool* and an acked steer when
    *steered*."""

    def __init__(
        self, stop_reason: str, steered: bool = False, *, tool: bool = False, text: str = ""
    ) -> None:
        self.stop_reason = stop_reason
        self.steered = steered
        self.tool = tool
        self.text = text

    async def stream(self, message: str, **kw: Any):
        if self.tool:
            yield AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="fs_read")
        if self.steered:
            yield AcpEvent(kind=EVENT_STEER_CONSUMED)
        if self.text:
            yield AcpEvent(kind=EVENT_TEXT_CHUNK, text=self.text)
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason=self.stop_reason)


def _telegram(tmp_path: Path) -> tuple[Any, Callable[[], str]]:
    client = TelegramFake()
    renderer = TelegramRenderer(
        client, 55, TELEGRAM_CAPABILITIES, session_key="telegram:1:0"  # type: ignore[arg-type]
    )
    return renderer, lambda: "\n".join(
        [text for text, *_ in client.sent] + [edit[1] for edit in client.edits]
    )


def _feishu(tmp_path: Path) -> tuple[Any, Callable[[], str]]:
    client = FeishuFake()
    return feishu_renderer(client), lambda: "\n".join(text for _, text in client.replies)


def _imessage(tmp_path: Path) -> tuple[Any, Callable[[], str]]:
    client = IMessageFake()
    return imessage_renderer(client), lambda: "\n".join(client.sent)


def _whatsapp(tmp_path: Path) -> tuple[Any, Callable[[], str]]:
    renderer, transport, client = whatsapp_make()
    return renderer, lambda: "\n".join(
        [str(sent[1]) for sent in transport.sent] + [text for _, text in client.edits]
    )


def _teams(tmp_path: Path) -> tuple[Any, Callable[[], str]]:
    client = TeamsFake()
    renderer = TeamsRenderer(
        client, "conv-1", "https://smba.trafficmanager.net/", TEAMS_CAPABILITIES
    )
    return renderer, lambda: "\n".join(client.sent + [text for _, text in client.updates])


def _webex(tmp_path: Path) -> tuple[Any, Callable[[], str]]:
    client = WebexFake()
    return webex_renderer(client), lambda: "\n".join(
        [text for _, text in client.sent] + [text for _, _, text in client.edits]
    )


def _wecom(tmp_path: Path) -> tuple[Any, Callable[[], str]]:
    client = WeComFake()
    return wecom_renderer(client), lambda: "\n".join(
        [frame["content"] for frame in client.frames] + [text for _, text in client.replies]
    )


def _weixin(tmp_path: Path) -> tuple[Any, Callable[[], str]]:
    client = WeixinFake()
    renderer = WeixinRenderer(
        client,
        "userA",
        WEIXIN_CAPABILITIES,
        ctx_store=ContextTokenStore(str(tmp_path)),
        account_id="acct1",
    )
    return renderer, lambda: "\n".join(sent["text"] for sent in client.sent)


_BRIDGES = {
    "telegram": _telegram,
    "feishu": _feishu,
    "imessage": _imessage,
    "whatsapp": _whatsapp,
    "teams": _teams,
    "webex": _webex,
    "wecom": _wecom,
    "weixin": _weixin,
}


#: The bridges that speak Chinese to their users.
_CHINESE_BRIDGES = frozenset({"feishu", "wecom", "weixin"})


def _shown(bridge: str, notice: str) -> str:
    """The words *bridge* posts for the driver's *notice*."""
    return empty_turn_notice_zh(notice) if bridge in _CHINESE_BRIDGES else notice


def _run(
    bridge: str,
    stop_reason: str,
    tmp_path: Path,
    steered: bool = False,
    *,
    tool: bool = False,
    text: str = "",
) -> tuple[str, TurnDriver]:
    screen, driver, _ = _turn(bridge, stop_reason, tmp_path, steered, tool=tool, text=text)
    return screen, driver


def _turn(
    bridge: str,
    stop_reason: str,
    tmp_path: Path,
    steered: bool = False,
    *,
    tool: bool = False,
    text: str = "",
    guarded: bool = False,
) -> tuple[str, TurnDriver, str]:
    """:func:`_run`, plus the text the driver returned (what the transcript files).

    *guarded* hands the driver the renderer inside the shared pipeline's
    compaction-retry guard, as ``ChannelTurns`` does on every channel.
    """
    renderer, screen = _BRIDGES[bridge](tmp_path)
    provider = _Provider(stop_reason, steered, tool=tool, text=text)
    seen = _TransientCompactionRetryGuard(renderer) if guarded else renderer
    driver = TurnDriver(provider, seen, approval_mode="auto")

    async def turn() -> str:
        try:
            return await driver.run("x")
        finally:
            await renderer.close()

    returned = asyncio.run(turn())
    return screen(), driver, returned


@pytest.mark.parametrize("bridge", sorted(_BRIDGES))
@pytest.mark.parametrize(
    ("stop_reason", "sentence"),
    [
        ("end_turn", EMPTY_TURN_NOTICE),
        ("refusal", EMPTY_TURN_NOTICE_REFUSAL),
        ("error: tool stall", EMPTY_TURN_NOTICE_ERROR.format(reason="tool stall")),
    ],
    ids=["empty-end", "refusal", "error-terminal"],
)
def test_a_textless_turn_says_why(
    bridge: str, stop_reason: str, sentence: str, tmp_path: Path
) -> None:
    screen, driver = _run(bridge, stop_reason, tmp_path)
    assert driver.empty_turn_notice == sentence, "the recorded verdict stays English"
    assert _shown(bridge, sentence) in screen, screen
    if bridge in _CHINESE_BRIDGES:
        assert sentence not in screen, screen


@pytest.mark.parametrize("bridge", sorted(_BRIDGES))
def test_a_steered_textless_turn_still_says_why(bridge: str, tmp_path: Path) -> None:
    """An acked steer seals the empty pre-steer segment, which is no reply."""
    screen, driver = _run(bridge, "end_turn", tmp_path, steered=True)
    assert driver.empty_turn_notice == EMPTY_TURN_NOTICE
    assert _shown(bridge, EMPTY_TURN_NOTICE) in screen, screen


@pytest.mark.parametrize("bridge", sorted(_BRIDGES))
@pytest.mark.parametrize(
    ("stop_reason", "sentence"),
    [
        ("end_turn", EMPTY_TURN_NOTICE_AFTER_WORK),
        ("error: tool stall", EMPTY_TURN_NOTICE_ERROR_AFTER_WORK.format(reason="tool stall")),
    ],
    ids=["end-after-work", "error-after-work"],
)
def test_a_textless_turn_after_a_tool_says_it_gave_no_closing_reply(
    bridge: str, stop_reason: str, sentence: str, tmp_path: Path
) -> None:
    """A tool's progress line is not a reply, wherever the bridge seals it."""
    screen, driver = _run(bridge, stop_reason, tmp_path, tool=True)
    assert driver.empty_turn_notice == sentence
    assert _shown(bridge, sentence) in screen, screen


@pytest.mark.parametrize("bridge", sorted(_BRIDGES))
def test_an_answer_is_shown_without_a_notice(bridge: str, tmp_path: Path) -> None:
    screen, driver = _run(bridge, "end_turn", tmp_path, text="the answer")
    assert driver.empty_turn_notice == ""
    assert "the answer" in screen, screen
    for notice in _every_notice_the_driver_can_state():
        assert _shown(bridge, notice) not in screen, screen


@pytest.mark.parametrize("bridge", sorted(_BRIDGES))
def test_a_cancelled_turn_is_not_given_a_notice(bridge: str, tmp_path: Path) -> None:
    screen, driver = _run(bridge, "cancelled", tmp_path)
    assert driver.empty_turn_notice == ""
    for notice in _every_notice_the_driver_can_state():
        assert _shown(bridge, notice) not in screen, screen


#: The opening line of an answer the turn never finished.
_PARTIAL = "I will look into that now."
#: Every ``error:`` terminal that is owed the after-text notice: each labelled
#: one bar the failed compaction (which the ACP layer already announces), and
#: one no label map knows.
_ERRORS_AFTER_TEXT = sorted(
    {*messaging_driver._ERROR_STOP_LABELS, "error: a value no map knows"}
    - {STOP_REASON_COMPACTION_FAILED}
)


def test_the_after_text_error_roster_has_labelled_reasons() -> None:
    assert {*messaging_driver._ERROR_STOP_LABELS} - {STOP_REASON_COMPACTION_FAILED}


@pytest.mark.parametrize("bridge", sorted(_BRIDGES))
@pytest.mark.parametrize("stop_reason", _ERRORS_AFTER_TEXT)
@pytest.mark.parametrize("guarded", [False, True], ids=["bare", "guarded"])
def test_an_error_after_text_is_named(
    bridge: str, stop_reason: str, guarded: bool, tmp_path: Path
) -> None:
    """The streamed text is the start of an answer, not the reply."""
    sentence = messaging_driver.empty_turn_notice(
        "", completed=True, stop_reason=stop_reason, productive=True
    )
    screen, driver, returned = _turn(bridge, stop_reason, tmp_path, text=_PARTIAL, guarded=guarded)
    assert _PARTIAL in screen, screen
    assert _shown(bridge, sentence) in screen, screen
    if bridge in _CHINESE_BRIDGES:
        assert sentence not in screen, screen
    assert returned == f"{_PARTIAL}\n\n{sentence}", "the transcript keeps the English sentence"
    assert driver.empty_turn_notice == ""


@pytest.mark.parametrize("bridge", sorted(_BRIDGES))
@pytest.mark.parametrize(
    "stop_reason",
    [
        STOP_REASON_COMPACTION_FAILED,
        STOP_REASON_END_TURN,
        messaging_driver.STOP_REASON_MAX_TURN_REQUESTS,
        *sorted(messaging_driver.UNFINISHED_STOP_REASONS),
    ],
)
def test_other_ends_after_text_get_no_error_notice(
    bridge: str, stop_reason: str, tmp_path: Path
) -> None:
    screen, driver = _run(bridge, stop_reason, tmp_path, text=_PARTIAL)
    assert _PARTIAL in screen, screen
    assert driver.empty_turn_notice == ""
    for notice in _every_notice_the_driver_can_state():
        assert _shown(bridge, notice) not in screen, screen


def _every_notice_the_driver_can_state() -> set[str]:
    reasons = [
        "",
        STOP_REASON_END_TURN,
        STOP_REASON_REFUSAL,
        STOP_REASON_CANCELLED,
        "error: a value no map knows",
        *messaging_driver._ERROR_STOP_LABELS,
    ]
    return {
        notice
        for reason in reasons
        for completed in (True, False)
        for productive in (True, False)
        if (
            notice := messaging_driver.empty_turn_notice(
                "", completed=completed, stop_reason=reason, productive=productive
            )
        )
    }


def test_every_driver_notice_has_a_chinese_copy() -> None:
    notices = _every_notice_the_driver_can_state()
    assert notices
    for notice in notices:
        chinese = empty_turn_notice_zh(notice)
        assert chinese != notice and not re.search("[A-Za-z]", chinese), (notice, chinese)
    labels = {*messaging_driver._ERROR_STOP_LABELS.values()}
    labels.add(messaging_driver._ERROR_STOP_GENERIC_LABEL)
    assert labels <= set(messaging_commands._EMPTY_TURN_ERROR_LABELS_ZH), labels
    assert empty_turn_notice_zh("") == ""
