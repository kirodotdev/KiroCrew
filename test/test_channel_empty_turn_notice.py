"""A turn that closes with no text reads as such on every bridge, not as a bare ``…``.

The driver states the empty-turn verdict once and hands it to the renderer on
``DONE`` (``Renderer.empty_turn_notice``), "to post where its bare placeholder
would otherwise go" (messaging spec, "The empty-turn verdict"), as Discord does.
Sealed with a bare ``…`` instead (or the error line only for a bare ``error``
stop), a model that returned nothing, a refusal, or a tool the watchdog judged
stuck would all read as a finished, empty reply. The real
``TurnDriver`` runs a scripted provider that streams no text into each bridge's
real renderer; the screen is everything the bridge's fake client was handed.
The three Chinese-language bridges post the same verdict in Chinese, while the
driver's sentence, the one the transcript records, stays English.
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
from test_wecom_renderer import FakeClient as WeComFake
from test_wecom_renderer import _renderer as wecom_renderer
from test_weixin_dispatch import FakeClient as WeixinFake
from test_whatsapp_turn_renderer import make as whatsapp_make

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_STEER_CONSUMED, AcpEvent
from kiro_crew.acp.types_stop import (
    STOP_REASON_CANCELLED,
    STOP_REASON_END_TURN,
    STOP_REASON_REFUSAL,
)
from kiro_crew.messaging import TurnDriver
from kiro_crew.messaging import commands as messaging_commands
from kiro_crew.messaging import driver as messaging_driver
from kiro_crew.messaging.commands import empty_turn_notice_zh
from kiro_crew.messaging.empty_turn_copy import (
    EMPTY_TURN_NOTICE,
    EMPTY_TURN_NOTICE_ERROR,
    EMPTY_TURN_NOTICE_REFUSAL,
)
from kiro_crew.telegram.renderer import TelegramRenderer
from kiro_crew.telegram.transport import TELEGRAM_CAPABILITIES
from kiro_crew.weixin.client import ContextTokenStore
from kiro_crew.weixin.transport import WEIXIN_CAPABILITIES
from kiro_crew.weixin.turn_renderer import WeixinRenderer


class _Provider:
    """A turn that streams no text and closes with *stop_reason*, after an
    acked steer when *steered*."""

    def __init__(self, stop_reason: str, steered: bool = False) -> None:
        self.stop_reason = stop_reason
        self.steered = steered

    async def stream(self, message: str, **kw: Any):
        if self.steered:
            yield AcpEvent(kind=EVENT_STEER_CONSUMED)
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
    "wecom": _wecom,
    "weixin": _weixin,
}


#: The bridges that speak Chinese to their users.
_CHINESE_BRIDGES = frozenset({"feishu", "wecom", "weixin"})


def _shown(bridge: str, notice: str) -> str:
    """The words *bridge* posts for the driver's *notice*."""
    return empty_turn_notice_zh(notice) if bridge in _CHINESE_BRIDGES else notice


def _run(
    bridge: str, stop_reason: str, tmp_path: Path, steered: bool = False
) -> tuple[str, TurnDriver]:
    renderer, screen = _BRIDGES[bridge](tmp_path)
    driver = TurnDriver(_Provider(stop_reason, steered), renderer, approval_mode="auto")

    async def turn() -> None:
        await driver.run("x")
        await renderer.close()

    asyncio.run(turn())
    return screen(), driver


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
def test_a_cancelled_turn_is_not_given_a_notice(bridge: str, tmp_path: Path) -> None:
    screen, driver = _run(bridge, "cancelled", tmp_path)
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
