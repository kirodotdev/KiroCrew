"""Slack's transport renderer shows a thinking tag pair the reply writes as code.

A ``<thinking>`` pair inside a fenced block or inline code is text the reply shows,
so a reply about the tags, or a prompt template holding them, arrives whole on the
transport renderer (the default path), which reads the whole reply at the end of the
turn. Reasoning written in prose is removed as it always was.
"""

from __future__ import annotations

import asyncio

import pytest
from test_slack_renderer import _Provider, _RecSlack

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.messaging import TurnDriver
from kiro_crew.slack.renderer import SlackRenderer

INLINE = "Use `<thinking>` and `</thinking>` tags around the plan, then answer."
TEMPLATE = "A prompt template:\n\n```\n<thinking>plan here</thinking>\nanswer here\n```\n\nEnd."
PROSE = "Plan:\n<thinking>plan</thinking>Answer."
LONE = "Answer <thinking>still"


@pytest.mark.parametrize(
    ("chunks", "shown"),
    [
        (["Use `", INLINE[5:]], INLINE),
        ([TEMPLATE[:24], TEMPLATE[24:]], TEMPLATE),
        (["Plan:\n", PROSE[6:]], "Plan:\nAnswer."),
        # A lone opener stays: Slack hides no partial block.
        ([LONE], LONE),
    ],
    ids=["inline-code", "fenced-block", "prose-block", "lone-opener"],
)
def test_the_transport_renderer_sends_the_reply_as_shown(chunks: list[str], shown: str) -> None:
    rec = _RecSlack()
    renderer = SlackRenderer(rec, "C1", "t1", reactions_enabled=False)
    events = [AcpEvent(kind=EVENT_TEXT_CHUNK, text=chunk) for chunk in chunks]
    provider = _Provider([*events, AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")])
    asyncio.run(TurnDriver(provider, renderer, approval_mode="auto").run("hi"))

    streamed = "".join(kw["text"] for m, kw in rec.calls if m == "append_stream")
    assert streamed == shown
