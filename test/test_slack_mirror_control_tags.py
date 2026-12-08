"""A mirrored reply carries no control-tag comment the agent wrote, on Slack or elsewhere."""

from __future__ import annotations

import inspect
from typing import Any

import pytest
from turn_harness import TurnContext, TurnScript, run_turn

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.dashboard import chat_runner
from kiro_crew.messaging.egress import channel_egress_parts
from kiro_crew.slack.client import SlackClientOps
from kiro_crew.telegram.transport import TELEGRAM_CAPABILITIES

_DONE = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)
_TAG = "<!-- keep-visible -->"
_ACK = "[STEERING steer-1a2b3c4d-0e5f: Posted both comments on the PR.]"


class _RecordingSlack:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __getattr__(self, name: str) -> Any:
        declared = getattr(SlackClientOps, name, None) if not name.startswith("_") else None
        if not inspect.iscoroutinefunction(declared):
            raise AttributeError(name)
        signature = inspect.signature(declared)

        async def _call(*args: Any, **kwargs: Any) -> Any:
            bound = signature.bind(self, *args, **kwargs)
            bound.apply_defaults()
            self.calls.append((name, dict(bound.arguments)))
            return None if name == "start_stream" else f"{name}-ts"

        return _call

    def thread_text(self) -> str:
        return "\n".join(a.get("text", "") for n, a in self.calls if n == "post_message")


async def _mirrored(*rows: str) -> _RecordingSlack:
    """Run one linked turn whose text *rows* are separated by tool calls ("" = none)."""
    slack = _RecordingSlack()

    def _linked(ctx: TurnContext) -> None:
        ctx.state.slack_client = slack
        ctx.state.sessions.set_slack_link("dashboard:chat-1", "thread-1", "C-1")

    events: list[AcpEvent] = []
    for i, text in enumerate(rows):
        if i:
            events.append(
                AcpEvent(
                    kind=EVENT_TOOL_CALL, tool_call_id=f"t{i}", title=f"read_{i}", tool_kind="read"
                )
            )
        if text:
            events.append(AcpEvent(kind=EVENT_TEXT_CHUNK, text=text))
    await run_turn(TurnScript(events=[*events, _DONE], setup=_linked))
    return slack


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first", "last"),
    [
        (f"Report: three findings.\n\n{_TAG}", "Anything else?"),
        (f"Report: three findings.\n\n{_TAG}", ""),
        ("Report: three findings.", f"All done.\n\n{_TAG}"),
        ("Report: three findings.\n\n<!-- deliver:slack -->", "Anything else?"),
        (f"Report: three findings.\n\n{_TAG.upper()}", "Anything else?"),
        (f"Report: three findings.\n\n{_TAG}\n{_ACK}", "Anything else?"),
        ("Report: three findings.", f"All done.\n\n{_TAG}\n{_ACK}"),
    ],
    ids=[
        "mid-turn-marker",
        "marker-only-before-last-tool",
        "marker-at-tail",
        "deliver-tag",
        "upper-case-tag",
        "mid-turn-marker-then-ack",
        "tail-marker-then-ack",
    ],
)
async def test_the_marker_is_not_posted_to_the_thread(first: str, last: str) -> None:
    slack = await _mirrored(first, last)
    posted = slack.thread_text()
    assert "Report: three findings." in posted or "All done." in posted
    assert "<!--" not in posted


@pytest.mark.asyncio
async def test_a_mid_turn_marker_is_not_sent_to_a_linked_telegram_chat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The channel-neutral leg reads the same rows; its egress strips only a tag
    # that ends the text it is handed, so a mid-turn row's tag must go before.
    handed: list[str] = []

    async def _record(state: Any, session_key: str, text: str, *, slot: Any = None) -> None:
        handed.append(text)

    monkeypatch.setattr(chat_runner, "_deliver_cross_surface_reply", _record)
    tool = AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="t1", title="read_1", tool_kind="read")
    await run_turn(
        TurnScript(
            events=[
                AcpEvent(kind=EVENT_TEXT_CHUNK, text=f"Report: three findings.\n\n{_TAG}"),
                tool,
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="Anything else?"),
                _DONE,
            ]
        )
    )
    assert len(handed) == 1
    sent = "\n".join(
        await channel_egress_parts(handed[0], TELEGRAM_CAPABILITIES, number_options=True)
    )
    assert "Report: three findings." in sent and "Anything else?" in sent
    assert "<!--" not in sent


@pytest.mark.asyncio
async def test_a_tag_only_mid_turn_row_adds_no_blank_lines() -> None:
    slack = await _mirrored("Report: three findings.", _TAG, "All done.")
    assert "Report: three findings.\n\nAll done." in slack.thread_text()


@pytest.mark.asyncio
async def test_a_tag_only_last_row_keeps_an_earlier_ask_superseded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The tag-only row is still the newest row once its tag is gone, so the
    # earlier [OPTIONS:] ask is not offered as the turn's final question.
    handed: list[str] = []

    async def _record(state: Any, session_key: str, text: str, *, slot: Any = None) -> None:
        handed.append(text)

    monkeypatch.setattr(chat_runner, "_deliver_cross_surface_reply", _record)
    slack = await _mirrored("Pick one.\n\n[OPTIONS: Alpha | Beta]", _TAG)
    assert "Pick one." in slack.thread_text()
    assert "Alpha" not in repr(slack.calls)
    assert len(handed) == 1
    assert "Pick one." in handed[0] and "Alpha" not in handed[0]
    assert "<!--" not in handed[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("first", "kept"),
    [
        (f"Write `{_TAG}` as the last line.\n\n{_TAG}", f"Write `{_TAG}` as the last line."),
        (f"Example:\n```html\n{_TAG}\n```", _TAG),
    ],
    ids=["inline-code", "closed-fence-ends-row"],
)
async def test_a_quoted_marker_in_code_and_the_rest_of_the_reply_are_kept(
    first: str, kept: str
) -> None:
    slack = await _mirrored(first, "Second part.")
    posted = slack.thread_text()
    assert kept in posted
    assert posted.count("<!--") == 1
    assert "Second part." in posted
