"""A Slack turn that closes with no text says why, as the other bridges do.

The driver states the empty-turn verdict once and hands it to the renderer on
``DONE`` (``Renderer.empty_turn_notice``), "to post where its bare placeholder
would otherwise go" (messaging spec, "The empty-turn verdict"). The real
``TurnDriver`` runs a scripted provider that streams no text into the real
``SlackRenderer``; the screen is everything the recording client was handed.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_slack_renderer import _RecSlack

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TOOL_CALL, STOP_REASON_TOOL_STALL, AcpEvent
from kiro_crew.messaging import TurnDriver
from kiro_crew.messaging.driver import _ERROR_STOP_LABELS
from kiro_crew.messaging.empty_turn_copy import (
    EMPTY_TURN_NOTICE,
    EMPTY_TURN_NOTICE_AFTER_WORK,
    EMPTY_TURN_NOTICE_ERROR,
    EMPTY_TURN_NOTICE_REFUSAL,
)
from kiro_crew.slack.renderer import SlackRenderer


class _Provider:
    """A turn that streams no text and closes with *stop_reason*."""

    def __init__(self, stop_reason: str, *, work: bool = False) -> None:
        self.stop_reason = stop_reason
        self.work = work

    async def stream(self, message: str, **kw: Any):
        if self.work:
            yield AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="x", title="grep", tool_final=False)
            yield AcpEvent(
                kind=EVENT_TOOL_CALL, tool_call_id="x", tool_output="ok", tool_final=True
            )
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason=self.stop_reason)


def _screen(rec: _RecSlack) -> str:
    parts: list[str] = []
    for _, kw in rec.calls:
        for key in ("text", "final_text"):
            if kw.get(key):
                parts.append(str(kw[key]))
        parts.append(str(kw.get("blocks") or ""))
    return "\n".join(parts)


def _run(stop_reason: str, *, work: bool) -> tuple[str, TurnDriver]:
    rec = _RecSlack()
    renderer = SlackRenderer(rec, "C1", "t1", reactions_enabled=False)
    driver = TurnDriver(_Provider(stop_reason, work=work), renderer, approval_mode="auto")

    async def turn() -> None:
        await renderer.on_turn_start()
        await driver.run("x")
        await renderer.close()

    asyncio.run(turn())
    return _screen(rec), driver


@pytest.mark.parametrize(
    ("stop_reason", "work", "sentence"),
    [
        ("end_turn", False, EMPTY_TURN_NOTICE),
        ("end_turn", True, EMPTY_TURN_NOTICE_AFTER_WORK),
        ("refusal", False, EMPTY_TURN_NOTICE_REFUSAL),
        (
            STOP_REASON_TOOL_STALL,
            False,
            EMPTY_TURN_NOTICE_ERROR.format(reason=_ERROR_STOP_LABELS[STOP_REASON_TOOL_STALL]),
        ),
    ],
    ids=["empty-end", "end-after-work", "refusal", "error-terminal"],
)
def test_a_textless_turn_says_why(stop_reason: str, work: bool, sentence: str) -> None:
    screen, driver = _run(stop_reason, work=work)
    assert driver.empty_turn_notice, "the driver owes the channel a verdict"
    assert sentence in screen, screen


def test_a_cancelled_turn_is_not_given_a_notice() -> None:
    screen, driver = _run("cancelled", work=False)
    assert driver.empty_turn_notice == ""
    for sentence in (EMPTY_TURN_NOTICE, EMPTY_TURN_NOTICE_AFTER_WORK, EMPTY_TURN_NOTICE_REFUSAL):
        assert sentence not in screen, screen
