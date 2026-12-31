"""A claude compaction notice does not stop a channel's transient-compaction replay.

The claude adapter reports an automatic compaction as assistant text
("Compacting...", then "Compacting failed: <reason>"), and the ACP layer marks
each such chunk ``control_notice``. Both channel replay guards (the shared
pipeline's and Slack's) must read that text as a notice rather than as the
model's answer: a throttled compaction that only printed its notices is replayed,
and one where the model then wrote text or ran a tool still gives up.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from channel_turn_fakes import (
    FakeSessions,
    RecordingRenderer,
    ScriptedProvider,
    answer,
    compaction_status,
    complete,
    text,
    tool_call,
)
from channel_turns_helpers import governance_fixture  # noqa: F401
from channel_turns_helpers import published_fixture  # noqa: F401
from channel_turns_helpers import spooled_fixture  # noqa: F401
from channel_turns_helpers import _answer, _turns
from slack_handler_helpers import _clean_approval_state  # noqa: F401
from slack_handler_helpers import FakeSessionManager
from test_claude_compaction_notice_once import _client, _text, _turn
from test_slack_handler_turn_outcomes import _answered, _SequencedProvider

from conftest import MockSlackClient
from kiro_crew.acp.types import (
    EVENT_COMPACTION_STATUS,
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    STOP_REASON_COMPACTION_FAILED,
    AcpEvent,
)
from kiro_crew.slack.handler import handle_message


def _notice(chunk: str) -> AcpEvent:
    return AcpEvent(kind=EVENT_TEXT_CHUNK, text=chunk, control_notice=True)


def _claude_compaction_failed() -> list[AcpEvent]:
    """What the claude client yields for an automatic compaction that fails."""
    return [
        compaction_status("started"),
        _notice("Compacting...\n\n"),
        compaction_status("failed"),
        _notice("Compacting failed: rate limit exceeded\n\n"),
    ]


_AFTER = [
    pytest.param([], True, id="only-the-notices"),
    pytest.param([text("part")], False, id="notices-then-text"),
    pytest.param([tool_call()], False, id="notices-then-a-tool-call"),
]


class TestTheChannelPipeline:
    @pytest.mark.parametrize(("after", "replayed"), _AFTER)
    def test_a_claude_notice_alone_does_not_block_the_replay(self, after, replayed) -> None:
        first = ScriptedProvider(
            [*_claude_compaction_failed(), *after, complete(STOP_REASON_COMPACTION_FAILED)],
            transient=True,
        )
        second = ScriptedProvider(answer())
        sessions = FakeSessions(first, second)

        _answer(_turns(sessions))

        assert (second.prompts == ["hi"]) is replayed
        assert sessions.count("reset") == 1

    def test_a_permanent_failure_after_the_notices_is_not_replayed(self) -> None:
        first = ScriptedProvider(
            [*_claude_compaction_failed(), complete(STOP_REASON_COMPACTION_FAILED)],
            transient=False,
        )
        second = ScriptedProvider(answer())

        _answer(_turns(FakeSessions(first, second)))

        assert second.prompts == []


def _slack_tool_call() -> AcpEvent:
    return AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id="tc1", title="Run a tool")


_SLACK_AFTER = [
    pytest.param([], 2, id="only-the-notices"),
    pytest.param([AcpEvent(kind=EVENT_TEXT_CHUNK, text="part")], 1, id="notices-then-text"),
    pytest.param([_slack_tool_call()], 1, id="notices-then-a-tool-call"),
]


def _slack_abandoned(after: list[Any]) -> list[AcpEvent]:
    return [
        AcpEvent(kind=EVENT_COMPACTION_STATUS, text="started"),
        _notice("Compacting...\n\n"),
        AcpEvent(kind=EVENT_COMPACTION_STATUS, text="failed"),
        _notice("Compacting failed: rate limit exceeded\n\n"),
        *after,
        AcpEvent(kind="complete", stop_reason=STOP_REASON_COMPACTION_FAILED),
    ]


def _notice_messages(slack: MockSlackClient) -> set[str]:
    """Every message the abandoned attempt wrote a compaction notice into."""
    return {args["ts"] for _, args in slack.actions if "Compacting" in str(args.get("text") or "")}


class TestSlack:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(("after", "turns"), _SLACK_AFTER)
    async def test_a_claude_notice_alone_does_not_block_the_replay(self, after, turns) -> None:
        provider = _SequencedProvider([_slack_abandoned(after), _answered()], transient=True)
        sessions = FakeSessionManager(provider)

        await handle_message(MockSlackClient(), sessions, "C1", "hello", "thread1", "msg1", "U1")

        assert provider.turns == turns
        assert "reset:thread1" in sessions.removed

    @pytest.mark.asyncio
    @pytest.mark.parametrize("streaming", [False, True], ids=["chat-update", "native-stream"])
    async def test_the_replay_takes_down_the_abandoned_notice_message(self, streaming) -> None:
        slack = MockSlackClient()
        slack._stream_enabled = streaming
        provider = _SequencedProvider([_slack_abandoned([]), _answered()], transient=True)

        await handle_message(
            slack, FakeSessionManager(provider), "C1", "hello", "thread1", "msg1", "U1"
        )

        assert provider.turns == 2
        shown = _notice_messages(slack)
        deleted = {args["ts"] for kind, args in slack.actions if kind == "delete"}
        assert shown and shown <= deleted
        if streaming:
            stopped = {args["ts"] for kind, args in slack.actions if kind == "stop_stream"}
            assert shown <= stopped

    @pytest.mark.asyncio
    async def test_a_permanent_failure_after_the_notices_is_not_replayed(self) -> None:
        provider = _SequencedProvider([_slack_abandoned([]), _answered()], transient=False)
        sessions = FakeSessionManager(provider)

        await handle_message(MockSlackClient(), sessions, "C1", "hello", "thread1", "msg1", "U1")

        assert provider.turns == 1


#: A throttled compaction on claude-agent-acp 0.70.0, then Claude Code's own copy of
#: its reason, which the adapter forwards under the SDK message that carried it.
_COPY_REASON = "rate limit exceeded"
#: What a channel posts for it: every chunk, the copy included.
_COPY_POSTED = f"Compacting...\n\nCompacting failed: {_COPY_REASON}.{_COPY_REASON}."


async def _claude_failure_with_its_copy() -> list[AcpEvent]:
    """What ``ClaudeAcpClient`` yields for those frames on a session whose text named a
    message, up to the end of the turn the backend then abandons."""
    client = _client()
    await _turn(client, [_text("ok", "msg_a")])  # the session's earlier answer
    frames = [
        _text("Compacting..."),
        _text(f"\n\nCompacting failed: {_COPY_REASON}."),
        _text(f"{_COPY_REASON}.", "881f0eb5-4043-4d4b-a4df-0898c8a12a10"),
    ]
    return [e for e in await _turn(client, frames) if e.kind != EVENT_COMPLETE]


class TestClaudeCodesCopyOfTheReason:
    """The copy is the command's own output, which a channel posts and counts as text
    that landed, so the throttled compaction is not replayed."""

    def test_the_channel_pipeline_posts_it_and_gives_up(self) -> None:
        events = asyncio.run(_claude_failure_with_its_copy())
        first = ScriptedProvider([*events, complete(STOP_REASON_COMPACTION_FAILED)], transient=True)
        second = ScriptedProvider(answer())
        renderer = RecordingRenderer()

        _answer(_turns(FakeSessions(first, second)), renderer=renderer)

        assert second.prompts == []
        assert "".join(renderer.shown) == _COPY_POSTED
        assert [done.stop_reason for done in renderer.done] == [STOP_REASON_COMPACTION_FAILED]

    @pytest.mark.asyncio
    async def test_slack_posts_it_and_gives_up(self) -> None:
        abandoned = [
            *await _claude_failure_with_its_copy(),
            AcpEvent(kind="complete", stop_reason=STOP_REASON_COMPACTION_FAILED),
        ]
        provider = _SequencedProvider([abandoned, _answered()], transient=True)
        slack = MockSlackClient()

        await handle_message(
            slack, FakeSessionManager(provider), "C1", "hello", "thread1", "msg1", "U1"
        )

        assert provider.turns == 1
        updates = [args.get("text") for kind, args in slack.actions if kind == "update"]
        assert updates[-1] == _COPY_POSTED
