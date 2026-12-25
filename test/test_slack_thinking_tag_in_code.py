"""Slack shows a thinking tag pair the reply writes as code.

A ``<thinking>`` pair inside a fenced block or inline code is text the reply shows,
so a reply about the tags, or a prompt template holding them, arrives whole. The
transport renderer (the default path) reads the whole reply at the end of the turn.
The native path appends its live stream about once a second and cannot take a send
back, so each send is read in the answer's whole text since the last wait: a fence or
inline code an earlier send opened still makes a tag code, and a closer of a fence an
earlier send opened is read as a closer. Its final copy reads the whole reply. Reasoning
written in prose is removed as before, save the text after a prose block an earlier send
opened, which is read as if that block were gone.
"""

from __future__ import annotations

import asyncio

import pytest
from test_slack_renderer import _Provider, _RecSlack
from test_slack_stream_held_tail import FakeProvider, _appends, _run, _text, _TrackSessions

from conftest import MockSlackClient
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.messaging import TurnDriver
from kiro_crew.slack import handler as slack_handler
from kiro_crew.slack.handler import _THINKING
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


@pytest.mark.parametrize(
    "reply", [INLINE, TEMPLATE, LONE], ids=["inline-code", "fenced-block", "lone-opener"]
)
def test_the_native_stream_sends_a_tag_pair_shown_as_code_as_written(
    monkeypatch: pytest.MonkeyPatch, reply: str
) -> None:
    # Each chunk is its own send, cut at the first tag, so the backtick or the fence that
    # makes the tags code goes out one send before the pair.
    monkeypatch.setattr(slack_handler, "_EDIT_INTERVAL", 0.0)
    at = reply.index("<thinking>")
    slack, _sessions = _run([_text(reply[:at]), _text(reply[at:])])

    assert "".join(text for _ts, text in _appends(slack)) == reply


AFTER_BLOCK = [
    "Code:\n```py\n",
    "x = 1\n",
    "```\n\nNow <thinking>secret plan</thinking>the answer.\n",
]


@pytest.mark.parametrize(
    ("chunks", "shown"),
    [
        ([PROSE], "Plan:\nAnswer."),
        # The send that closes a fence opened two sends earlier reads that ``` as its
        # closer, so the reasoning after the block is prose.
        (AFTER_BLOCK, "Code:\n```py\nx = 1\n```\n\nNow the answer.\n"),
        # The opener went out in an earlier send, so the stream shows it. Of the rest only
        # the pair the later send holds whole goes, as when each send was read alone.
        (
            ["Plan:\n<thinking>a", " b <thinking>c</thinking>Answer."],
            "Plan:\n<thinking>a b Answer.",
        ),
    ],
    ids=["prose-block", "after-a-fence-an-earlier-send-opened", "a-block-an-earlier-send-opened"],
)
def test_the_native_stream_still_removes_prose_reasoning(
    monkeypatch: pytest.MonkeyPatch, chunks: list[str], shown: str
) -> None:
    monkeypatch.setattr(slack_handler, "_EDIT_INTERVAL", 0.0)
    slack, _sessions = _run([_text(chunk) for chunk in chunks])

    assert "".join(text for _ts, text in _appends(slack)) == shown


@pytest.mark.parametrize(
    ("reply", "kept", "gone"),
    [(TEMPLATE, "plan here", None), (PROSE, "Answer.", "plan")],
    ids=["fenced-block", "prose-block"],
)
def test_the_native_final_copy_reads_the_whole_reply(
    reply: str, kept: str, gone: str | None
) -> None:
    # Without a stream the final copy is the reply's only send.
    slack = MockSlackClient()
    sessions = _TrackSessions(FakeProvider([_text(reply[:24]), _text(reply[24:])]))
    asyncio.run(slack_handler.handle_message(slack, sessions, "C1", "q?", None, "msg1", "U1"))

    # The reply's placeholder, not the reasoning slot above it.
    (answer_ts,) = [
        kw["ts"] for name, kw in slack.actions if name == "post" and kw["text"] == _THINKING
    ]
    updates = [kw for name, kw in slack.actions if name == "update" and kw["ts"] == answer_ts]
    final = updates[-1]["text"]
    assert kept in final
    assert gone is None or gone not in final
