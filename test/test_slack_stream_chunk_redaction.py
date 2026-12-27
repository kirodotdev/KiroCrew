"""Regression test for #60678: split credentials across Slack stream chunks."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

from kiro_crew.slack.handler_runtime.stream import _AnswerStream
from kiro_crew.testing.synthetic_credentials import synth


def test_split_slack_bot_token_is_redacted_whole_in_stream() -> None:
    """A credential split across two chunks must not leak its tail to Slack."""
    token = (
        f"xoxb-{synth(10, '0123456789', seed=1)}"
        f"-{synth(13, '0123456789', seed=2)}"
        f"-{synth(24, seed=3)}"
    )
    split = 20
    tail = token[split:]
    chunk1 = f"The token is {token[:split]}"
    chunk2 = f"{tail} and that is all."

    appended: list[str] = []

    async def _append_stream(channel: str, ts: str, text: str) -> bool:
        appended.append(text)
        return True

    slack = AsyncMock()
    slack.start_stream = AsyncMock(return_value="1.0")
    slack.append_stream = AsyncMock(side_effect=_append_stream)
    slack.stop_stream = AsyncMock(return_value=True)
    slack.set_thread_status = AsyncMock(return_value=None)

    stream = _AnswerStream(
        slack=slack,
        channel="C123",
        reply_ts="0.0",
        team_id="T123",
        user_id="U123",
        channel_activation=None,
        show_thinking=False,
    )
    stream.use_slack_stream = True
    stream.stream_ts = "1.0"

    async def _run() -> None:
        await stream._project_text(chunk1)
        await stream.flush()
        await stream._project_text(chunk2)
        await stream.flush()
        await stream.settle_tail(redacted=stream.had_redaction)

    asyncio.run(_run())

    joined = "".join(appended)
    assert tail not in joined, f"secret tail leaked onto Slack stream: {appended!r}"
    assert "[REDACTED" in joined
    assert stream.had_redaction is True
