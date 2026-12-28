"""Regression tests: Slack stream redaction and downstream redacted sinks."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from kiro_crew.slack import handler
from kiro_crew.slack.handler import _AnswerStream, extract_options
from kiro_crew.testing.synthetic_credentials import github_classic, synth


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


@pytest.mark.parametrize("overwrite_ok", [True, False])
def test_credential_only_stream_sets_delivered_from_redaction_overwrite(
    overwrite_ok: bool,
) -> None:
    """When StreamRedactor holds the whole reply, overwrite landing decides delivered."""
    token = github_classic(seed=201)

    slack = AsyncMock()
    slack.start_stream = AsyncMock(return_value="1.0")
    slack.append_stream = AsyncMock(return_value=True)
    slack.stop_stream = AsyncMock(return_value=True)
    slack.update_message = AsyncMock(
        return_value=None if overwrite_ok else None,
        side_effect=None if overwrite_ok else RuntimeError("update failed"),
    )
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
        await stream._project_text(token)
        await stream.flush()
        await stream.finish(stream.accumulated)
        assert stream.delivered is False
        await stream.seal("[REDACTED: credential]", redacted=True)

    asyncio.run(_run())

    assert stream.delivered is overwrite_ok


def test_extract_options_redacts_quoted_password_with_pipe_before_splitting() -> None:
    """A pipe inside a quoted password must not leak its tail as another option."""
    body, choices = extract_options('Pick one [OPTIONS: --password "sec|ret" | Cancel]')
    assert body == "Pick one"
    assert choices == ['--password "[REDACTED: credential]"', "Cancel"]
    assert all("ret" not in choice for choice in choices)


@pytest.mark.asyncio
async def test_deliver_answer_redacts_auto_title_and_late_link_backfill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Auto-title and late-link backfill receive redacted text, not raw credentials."""
    token = github_classic(seed=202)
    backfilled: list[str] = []
    auto_titled: list[str] = []

    def _capture_backfill(
        reply_ts: str,
        msg_ts: str,
        linked_session_key: str | None,
        stream_ts: str | None,
        accumulated: str,
        rotated_ts: list[str],
    ) -> None:
        backfilled.append(accumulated)

    async def _capture_auto_title(*args: object, **kwargs: object) -> None:
        auto_titled.append(str(args[6]))

    slack = AsyncMock()
    slack.post_message = AsyncMock(return_value="2.0")
    slack.post_blocks = AsyncMock(return_value="3.0")
    slack.delete_message = AsyncMock(return_value=None)
    slack.set_thread_status = AsyncMock(return_value=None)

    stream = _AnswerStream(
        slack=slack,
        channel="C123",
        reply_ts="1700000000.000001",
        team_id="T123",
        user_id="UOWNER",
        channel_activation=None,
        show_thinking=False,
    )
    stream.accumulated = f"Here is {token}"

    sessions = SimpleNamespace(is_cancelled=lambda _key, _ts: False)
    turn = SimpleNamespace(
        slack=slack,
        sessions=sessions,
        channel="C123",
        text="show token",
        thread_ts="1700000000.000001",
        msg_ts="1700000000.000002",
        user_id="UOWNER",
        conversation_log=None,
        consolidator=None,
        from_trusted_bot=False,
        channel_activation=None,
        had_voice_input=False,
        _t0=0.0,
        reply_ts="1700000000.000001",
        session_key="slack:1700000000.000001",
        _agent=None,
        _replayed=False,
        _stop_reason="end_turn",
        _turn_completed_ok=True,
        _unsent=False,
        _had_error=False,
        _wake=None,
        answer=stream,
        client=None,
        routed_link_key=None,
        clear_working_indicators=AsyncMock(return_value=None),
        book_success=lambda: None,
        book_failure=AsyncMock(return_value=None),
        release_permit=lambda: None,
        release_working_indicators=lambda: None,
    )

    monkeypatch.setattr(
        handler, "_dashboard_state", SimpleNamespace(get_linked_slot=lambda _ts: None)
    )
    monkeypatch.setattr(handler, "_backfill_late_link", _capture_backfill)
    monkeypatch.setattr(handler, "_maybe_auto_title_slack", _capture_auto_title)
    monkeypatch.setattr(
        handler.auto_title,
        "pin_record",
        AsyncMock(return_value=SimpleNamespace(state=handler.auto_title.RECORD_ABSENT)),
    )
    monkeypatch.setattr(handler.auto_title, "try_claim", lambda _key: True)

    await handler._deliver_answer(turn)
    for _ in range(5):
        await asyncio.sleep(0)

    assert backfilled and token not in backfilled[0] and "[REDACTED" in backfilled[0]
    assert auto_titled and token not in auto_titled[0] and "[REDACTED" in auto_titled[0]
